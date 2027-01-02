"""Bootstrap a standalone installation from a suite checkout, and run an installed version.

    python3 scripts/install.py install      # from a checkout: export HEAD, then install it
    agent-suite status                      # the launcher runs the `cli` version's install.py

`main()` decides where its own code runs. Inside the version store
(`$XDG_DATA_HOME/agent-suite/versions/<sha>`) it is an installed version:
it runs `install_cli` with itself as the journal writer. Anywhere else it
must be a Git checkout of the suite, the bootstrap:

1. Resolve the checkout's committed revision (`HEAD`, or `--revision`) to a
   full commit ID. Uncommitted work is never installed.
2. Read that commit's `install-meta.json` and stop with exit 2 when the
   recorded state schema is outside the range it supports.
3. Check the launcher and `cli` locations, stopping with exit 1 on anything
   that is not the suite's own.
4. Materialize the commit: export its runtime inputs from Git objects into a
   staging directory, verify every blob against its object ID, verify the
   tree digest, seal it read-only and rename it to `versions/<sha>`. An
   existing version directory is reused only when its digest matches.
5. Place the `cli` link and the protected launcher when absent, so the
   exported installer can recover its own journal through the launcher.
6. Run the exported `scripts/install.py` in a fresh interpreter, telling it
   to install its own revision with `local` provenance.
7. After it succeeds, point `cli` and the launcher at the new version when
   they still select an older one and every retained rollback target
   verifies (`install_launcher.promotion_problems`).

A dry run materializes the immutable version, which is never activated, so
the exported installer can plan against it; it places no launcher or `cli`
link and changes no state.

The tree digest (`sha256:<hex>`) covers every exported path with its Git
mode and object ID, in path order, directories included. It is computed
from the Git listing before export and from the disk after it, so a version
directory that gained, lost or changed anything no longer matches.

Standard library only, Python 3.12+.
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import os
import posixpath
import re
import secrets
import shutil
import stat
import subprocess
import sys
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

import install_cli
import install_git
import install_state
import install_transaction as it
from install_state import Paths

HANDOFF = "AGENT_SUITE_BOOTSTRAP_REVISION"
META_FILE = "install-meta.json"
LAUNCHER_SOURCE = "scripts/agent-suite"
ENTRY_SCRIPT = "scripts/install.py"
LAUNCHER_MARKER = b"# agent-suite launcher\n"

FILE_MODE, EXECUTABLE_MODE, LINK_MODE, DIRECTORY_MODE = "100644", "100755", "120000", "040000"
SEALED_FILE, SEALED_EXECUTABLE, SEALED_DIRECTORY = 0o444, 0o555, 0o555
LAUNCHER_PERMISSIONS = 0o555

_SHA = re.compile(r"[0-9a-f]{40}")
# Top-level files every version carries; everything else comes from the trees below.
_RUNTIME_FILES = frozenset({META_FILE, "LICENSE", "NOTICE", LAUNCHER_SOURCE, ENTRY_SCRIPT})
_RUNTIME_TREES = ("skills/", "platforms/")
_INSTALLER_MODULE = re.compile(r"scripts/install_[a-z_]+\.py")
# Written by Claude at runtime, or never meant to leave a machine.
_EXCLUDED_SKILL_CHILDREN = frozenset({"synced", ".trash"})
# Git runs with only these variables, so nothing in the caller's environment redirects its objects.
TREE_MODE = "40000"  # a subtree, as a raw tree object records it
# Only these trees can hold runtime inputs, so the export reads no others.
_RUNTIME_DIRECTORIES = ("skills", "platforms", "scripts")


class BootstrapError(Exception):
    """The bootstrap cannot proceed; `exit_code` follows the installer's exit codes."""

    def __init__(self, message: str, exit_code: int = install_cli.EXIT_USAGE) -> None:
        super().__init__(message)
        self.exit_code = exit_code


# ---------------------------------------------------------------- runtime inputs


@dataclasses.dataclass(frozen=True)
class TreeEntry:
    """One exported path as Git records it."""

    mode: str  # FILE_MODE, EXECUTABLE_MODE or LINK_MODE
    oid: str
    path: str  # relative, "/"-separated


def is_runtime_input(path: str) -> bool:
    """Whether a tracked path belongs in an installed version.

    Versions carry what installation and the installed harnesses read: the
    canonical skills, the platform views, the installer modules, the
    launcher and `install-meta.json`. Tests, evals, docs, CI and Git
    metadata stay behind, as does anything private by name.
    """
    parts = path.split("/")
    if any(part == "__pycache__" or part.startswith(".env") or part.endswith(".pyc") for part in parts):
        return False
    if path in _RUNTIME_FILES or _INSTALLER_MODULE.fullmatch(path):
        return True
    if path.startswith("skills/") and len(parts) > 2 and parts[1] in _EXCLUDED_SKILL_CHILDREN:
        return False
    return path.startswith(_RUNTIME_TREES)


def resolve_commit(repository: Path, revision: str | None = None) -> str:
    """The full commit ID `revision` (default `HEAD`) names in `repository`."""
    name = revision or "HEAD"
    if name.startswith("-"):
        raise BootstrapError(f"revision {name!r} is not a commit")
    result = _git(repository, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{name}^{{commit}}",
                  check=False)
    sha = result.stdout.decode().strip()
    if result.returncode != 0 or not _SHA.fullmatch(sha):
        raise BootstrapError(f"{repository}: {name} does not name a commit")
    return sha


def runtime_tree(repository: Path, sha: str) -> list[TreeEntry]:
    """The runtime inputs of commit `sha`, in path order, read from objects verified against `sha`.

    The commit and every tree on the way are hashed and compared with the
    ID that names them, so the listing is bound to `sha` whatever the
    repository's replace refs or configuration say. Every name is checked
    before it can become a path: no empty, `.`, `..` or `.git` component,
    and no two names in one tree that fold to the same name on a
    case-insensitive filesystem.
    """
    commit = _read_objects(repository, [sha], "commit")[0]
    if not commit.startswith(b"tree ") or not _SHA.fullmatch(commit[5:45].decode("ascii", "replace")):
        raise BootstrapError(f"commit {sha} does not name a tree", install_cli.EXIT_DRIFT)
    entries = []
    pending = [("", commit[5:45].decode())]
    while pending:
        bodies = _read_objects(repository, [oid for _, oid in pending], "tree")
        deeper = []
        for (prefix, _), body in zip(pending, bodies):
            for mode, name, oid in _tree_records(body, prefix or "the top-level tree"):
                path = prefix + name
                if mode == TREE_MODE:
                    if path in _RUNTIME_DIRECTORIES or path.startswith(_RUNTIME_TREES):
                        deeper.append((path + "/", oid))
                    continue
                if not is_runtime_input(path):
                    continue
                if mode not in (FILE_MODE, EXECUTABLE_MODE, LINK_MODE):
                    raise BootstrapError(f"{path}: mode {mode} cannot be exported")
                entries.append(TreeEntry(mode, oid, path))
        pending = deeper
    entries.sort(key=lambda e: e.path)
    missing = sorted({META_FILE, LAUNCHER_SOURCE, ENTRY_SCRIPT} - {e.path for e in entries})
    if missing:
        raise BootstrapError(f"commit {sha} lacks {', '.join(missing)}; it predates the standalone installer")
    return entries


def _tree_records(body: bytes, where: str) -> list[tuple[str, str, str]]:
    """The (mode, name, oid) records of a raw tree object, each name checked to be a safe path component."""
    records, offset, folded = [], 0, set()
    while offset < len(body):
        space = body.index(b" ", offset)
        end = body.index(b"\0", space)
        mode = body[offset:space].decode("ascii", "replace")
        name = body[space + 1:end].decode("utf-8", "surrogateescape")
        oid = body[end + 1:end + 21].hex()
        offset = end + 21
        if name in ("", ".", "..") or "/" in name or name.casefold() == ".git" or len(oid) != 40:
            raise BootstrapError(f"{where}: holds the unsafe name {name!r}", install_cli.EXIT_DRIFT)
        key = unicodedata.normalize("NFC", name).casefold()
        if key in folded:
            raise BootstrapError(f"{where}: holds two names that differ only in case or normalization "
                                 f"({name!r})", install_cli.EXIT_DRIFT)
        folded.add(key)
        records.append((mode, name, oid))
    return records


def listing_digest(entries: Iterable[TreeEntry]) -> str:
    """The tree digest of a Git listing, before anything is written."""
    records = {e.path: (e.mode, e.oid) for e in entries}
    for path in list(records):
        parent = posixpath.dirname(path)
        while parent:
            records.setdefault(parent, (DIRECTORY_MODE, "-"))
            parent = posixpath.dirname(parent)
    return _digest(records)


def tree_digest(root: Path) -> str:
    """The tree digest of an exported directory, as it is on disk now."""
    records: dict[str, tuple[str, str]] = {}

    def walk(directory: Path, prefix: str) -> None:
        with os.scandir(directory) as scan:
            children = sorted(scan, key=lambda e: e.name)
        for child in children:
            path = prefix + child.name
            status = child.stat(follow_symlinks=False)
            if stat.S_ISLNK(status.st_mode):
                records[path] = (LINK_MODE, _blob_id(os.fsencode(os.readlink(child.path))))
            elif stat.S_ISDIR(status.st_mode):
                records[path] = (DIRECTORY_MODE, "-")
                walk(Path(child.path), path + "/")
            elif stat.S_ISREG(status.st_mode):
                mode = EXECUTABLE_MODE if status.st_mode & stat.S_IXUSR else FILE_MODE
                records[path] = (mode, _blob_id(Path(child.path).read_bytes()))
            else:
                records[path] = ("other", "-")

    walk(root, "")
    return _digest(records)


def _digest(records: Mapping[str, tuple[str, str]]) -> str:
    hasher = hashlib.sha256()
    for path in sorted(records):
        mode, oid = records[path]
        hasher.update(f"{mode} {oid}\t".encode() + path.encode("utf-8", "surrogateescape") + b"\0")
    return f"sha256:{hasher.hexdigest()}"


def _blob_id(content: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(content) + content, usedforsecurity=False).hexdigest()


def _check_links(entries: Sequence[TreeEntry], contents: Mapping[str, bytes]) -> None:
    """Every exported link must be relative, traverse no other link, and reach an exported path."""
    files = {e.path for e in entries}
    links = {e.path for e in entries if e.mode == LINK_MODE}
    directories = {posixpath.dirname(p) for p in files}
    for directory in list(directories):
        while directory:
            directory = posixpath.dirname(directory)
            directories.add(directory)
    for entry in entries:
        if entry.mode != LINK_MODE:
            continue
        text = contents[entry.path].decode("utf-8", "surrogateescape")
        if not _link_reaches(entry.path, text, links, files | directories):
            raise BootstrapError(f"{entry.path}: link {text!r} does not reach an exported path",
                                 install_cli.EXIT_DRIFT)


def _link_reaches(path: str, text: str, links: set[str], exported: set[str]) -> bool:
    """Whether link text, walked component by component, stays inside and never passes through a link."""
    if not text or posixpath.isabs(text):
        return False
    parts = path.split("/")[:-1]
    components = [c for c in text.split("/") if c not in ("", ".")]
    for index, component in enumerate(components):
        if component == "..":
            if not parts:
                return False
            parts.pop()
        else:
            parts.append(component)
        if index < len(components) - 1 and "/".join(parts) in links:
            return False  # a later component would be resolved through another link
    return "/".join(parts) in exported


def _check_written_links(root: Path, entries: Sequence[TreeEntry]) -> None:
    """Every written link resolves, physically, to a path inside `root`."""
    inside = Path(os.path.realpath(root))
    for entry in entries:
        if entry.mode != LINK_MODE:
            continue
        try:
            resolved = Path(os.path.realpath(root / entry.path, strict=True))
        except OSError:
            resolved = None
        if resolved is None or not resolved.is_relative_to(inside):
            raise BootstrapError(f"{entry.path}: link does not resolve inside the export", install_cli.EXIT_DRIFT)


# ---------------------------------------------------------------- install-meta.json


@dataclasses.dataclass(frozen=True)
class InstallMeta:
    """The state schema range a version's installer reads and writes."""

    min_state_schema: int
    max_state_schema: int

    def supports(self, schema: int) -> bool:
        return self.min_state_schema <= schema <= self.max_state_schema


def parse_install_meta(raw: bytes, where: str) -> InstallMeta:
    try:
        data = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise BootstrapError(f"{where}: not valid JSON: {error}") from None
    keys = {"min_state_schema", "max_state_schema"}
    if not isinstance(data, dict) or data.keys() != keys or \
            any(type(data[k]) is not int or data[k] < 1 for k in keys) or \
            data["min_state_schema"] > data["max_state_schema"]:
        raise BootstrapError(f"{where}: must hold exactly min_state_schema <= max_state_schema, "
                             "both positive integers")
    return InstallMeta(data["min_state_schema"], data["max_state_schema"])


def read_install_meta(version_root: Path) -> InstallMeta:
    """A materialized version's `install-meta.json`, read without importing its code."""
    path = version_root / META_FILE
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise BootstrapError(f"{path}: cannot be read: {error.strerror}") from None
    return parse_install_meta(raw, str(path))


def recorded_state_schema(paths: Paths) -> int | None:
    """The schema version of the recorded manifest, or None when none exists or it is unreadable.

    An unreadable manifest is left for the installer to report.
    """
    return install_state.state_schema(paths)


def _check_state_compatible(paths: Paths, meta: InstallMeta, sha: str) -> None:
    schema = recorded_state_schema(paths)
    if schema is not None and not meta.supports(schema):
        raise BootstrapError(
            f"{paths.manifest}: state schema {schema} is outside the range revision {sha} supports "
            f"({meta.min_state_schema}-{meta.max_state_schema}); nothing was changed")


# ---------------------------------------------------------------- materialization


def materialize(paths: Paths, repository: Path, sha: str) -> str:
    """Make `versions/<sha>` hold commit `sha`'s runtime inputs; return its tree digest.

    Content comes from Git objects, never the working tree, and each blob is
    checked against its object ID. The directory appears only complete and
    sealed; an existing one is reused only when its digest matches.
    """
    final = paths.version(sha)  # raises ValueError for anything but a full commit ID
    entries = runtime_tree(repository, sha)
    expected = listing_digest(entries)
    _require_storage_ancestors(paths, final)
    if os.path.lexists(final):
        _check_existing(final, expected)
        return expected

    contents = _read_blobs(repository, entries)
    _check_links(entries, contents)
    _make_directories(paths, paths.versions, 0o755)
    staging = paths.versions / f".staging-{sha}-{secrets.token_hex(8)}"
    try:
        os.mkdir(staging, 0o700)
        _write_tree(staging, entries, contents)
        _check_written_links(staging, entries)
        actual = tree_digest(staging)
        if actual != expected:
            raise BootstrapError(f"the export of {sha} does not match its Git tree ({actual} != {expected})",
                                 install_cli.EXIT_DRIFT)
        seal(staging)
        try:
            os.rename(staging, final)
        except OSError:
            if not os.path.lexists(final):
                raise
            _check_existing(final, expected)  # another bootstrap materialized it first
    finally:
        if os.path.lexists(staging):
            remove_tree(staging)
    _fsync(paths.versions)
    return expected


def _check_existing(final: Path, expected: str) -> None:
    if final.is_symlink() or not final.is_dir():
        raise BootstrapError(f"{final}: is not a version directory", install_cli.EXIT_DRIFT)
    actual = tree_digest(final)
    if actual != expected:
        raise BootstrapError(f"{final}: does not match its commit ({actual}, expected {expected}); "
                             "it was changed after installation and is left as it is", install_cli.EXIT_DRIFT)


def _read_blobs(repository: Path, entries: Sequence[TreeEntry]) -> dict[str, bytes]:
    bodies = _read_objects(repository, [e.oid for e in entries], "blob")
    return {entry.path: body for entry, body in zip(entries, bodies)}


def _read_objects(repository: Path, oids: Sequence[str], kind: str) -> list[bytes]:
    """The bodies of `oids`, each of type `kind` and hashing to its own ID."""
    if not oids:
        return []
    request = b"".join(oid.encode() + b"\n" for oid in oids)
    output = _git(repository, "cat-file", "--batch", stdin=request).stdout
    bodies, offset = [], 0
    for expected in oids:
        end = output.index(b"\n", offset)
        header = output[offset:end].decode("ascii", "replace").split(" ")
        if len(header) != 3 or header[0] != expected or header[1] != kind:
            raise BootstrapError(f"object {expected} is not a {kind}", install_cli.EXIT_DRIFT)
        size = int(header[2])
        body = output[end + 1:end + 1 + size]
        offset = end + 2 + size
        if _object_id(kind, body) != expected:
            raise BootstrapError(f"object {expected} does not verify", install_cli.EXIT_DRIFT)
        bodies.append(body)
    return bodies


def _object_id(kind: str, body: bytes) -> str:
    return hashlib.sha1(b"%s %d\0" % (kind.encode(), len(body)) + body, usedforsecurity=False).hexdigest()


_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def _write_tree(root: Path, entries: Sequence[TreeEntry], contents: Mapping[str, bytes]) -> None:
    """Write `entries` under `root`, each relative to its parent's descriptor, never through a link."""
    descriptors = {"": os.open(root, _DIRECTORY_FLAGS)}

    def directory(path: str) -> int:
        if path not in descriptors:
            parent, _, name = path.rpartition("/")
            parent_descriptor = directory(parent)
            with contextlib.suppress(FileExistsError):
                os.mkdir(name, 0o700, dir_fd=parent_descriptor)
            try:
                descriptors[path] = os.open(name, _DIRECTORY_FLAGS, dir_fd=parent_descriptor)
            except OSError:
                raise BootstrapError(f"{path}: is not a directory in the export", install_cli.EXIT_DRIFT) from None
        return descriptors[path]

    try:
        for entry in entries:
            parent, _, name = entry.path.rpartition("/")
            where = directory(parent)
            body = contents[entry.path]
            if entry.mode == LINK_MODE:
                os.symlink(os.fsdecode(body), name, dir_fd=where)
                continue
            descriptor = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                                 0o600, dir_fd=where)
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(body)
                handle.flush()
                os.fsync(handle.fileno())
                os.fchmod(handle.fileno(), 0o700 if entry.mode == EXECUTABLE_MODE else 0o600)
    finally:
        for descriptor in descriptors.values():
            os.close(descriptor)


def seal(root: Path) -> None:
    """Make every file and directory under `root`, and `root` itself, read-only."""
    for directory, names, files in os.walk(root, topdown=False):
        for name in files:
            path = os.path.join(directory, name)
            status = os.lstat(path)
            if stat.S_ISREG(status.st_mode):
                os.chmod(path, SEALED_EXECUTABLE if status.st_mode & stat.S_IXUSR else SEALED_FILE)
        for name in names:
            path = os.path.join(directory, name)
            if not os.path.islink(path):
                os.chmod(path, SEALED_DIRECTORY)
    os.chmod(root, SEALED_DIRECTORY)


def remove_tree(root: Path) -> None:
    """Remove a staged or sealed tree, restoring write access to its directories first."""
    for directory, names, _ in os.walk(root):
        os.chmod(directory, 0o700)
        names[:] = [n for n in names if not os.path.islink(os.path.join(directory, n))]
    shutil.rmtree(root)


# ---------------------------------------------------------------- launcher and cli


@dataclasses.dataclass(frozen=True)
class EntryPoints:
    """What the bootstrap must do to the launcher and the `cli` link."""

    create_launcher: bool
    replace_launcher: bool
    create_cli: bool
    replace_cli: bool


def inspect_entry_points(paths: Paths, sha: str, launcher: bytes) -> EntryPoints:
    """Decide what the launcher and `cli` need for version `sha`, whose launcher is `launcher`.

    Raises exit 1 on anything at either location that is not the suite's own.
    """
    for path in (paths.launcher, paths.cli):
        _require_storage_ancestors(paths, path)
    installed = _lstat(paths.launcher)
    if installed is None:
        create_launcher, replace_launcher = True, False
    elif not stat.S_ISREG(installed.st_mode) or not _is_suite_launcher(paths.launcher):
        raise BootstrapError(f"{paths.launcher}: exists and is not the agent-suite launcher; "
                             "move it aside and rerun", install_cli.EXIT_DRIFT)
    else:
        create_launcher = False
        replace_launcher = paths.launcher.read_bytes() != launcher or \
            stat.S_IMODE(installed.st_mode) != LAUNCHER_PERMISSIONS

    target = str(paths.version(sha))
    cli = _lstat(paths.cli)
    if cli is None:
        return EntryPoints(create_launcher, replace_launcher, True, False)
    if not stat.S_ISLNK(cli.st_mode):
        raise BootstrapError(f"{paths.cli}: is not a link; move it aside and rerun", install_cli.EXIT_DRIFT)
    text = os.readlink(paths.cli)
    selected = Path(text)
    if selected.parent != paths.versions or not _SHA.fullmatch(selected.name):
        raise BootstrapError(f"{paths.cli}: links to {text}, outside the version store; "
                             "move it aside and rerun", install_cli.EXIT_DRIFT)
    if text == target:
        return EntryPoints(create_launcher, replace_launcher, False, False)
    if not os.path.isdir(text):
        return EntryPoints(create_launcher, replace_launcher, True, False)  # dangling: nothing to retain
    return EntryPoints(create_launcher, replace_launcher, False, True)


def place_launcher(paths: Paths, launcher_source: Path) -> None:
    """Atomically install the protected launcher copied from a version."""
    _make_directories(paths, paths.launcher.parent, 0o755)
    staged = paths.launcher.parent / f".agent-suite.{secrets.token_hex(8)}.tmp"
    try:
        descriptor = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(launcher_source.read_bytes())
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(staged, LAUNCHER_PERMISSIONS)
        os.replace(staged, paths.launcher)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(staged)
    _fsync(paths.launcher.parent)


def point_cli(paths: Paths, sha: str) -> None:
    """Atomically make `cli` select version `sha`."""
    _make_directories(paths, paths.data, 0o700)
    staged = paths.data / f".cli.{secrets.token_hex(8)}.tmp"
    os.symlink(str(paths.version(sha)), staged)
    try:
        os.replace(staged, paths.cli)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(staged)
    _fsync(paths.data)


def _is_suite_launcher(path: Path) -> bool:
    with contextlib.suppress(OSError), open(path, "rb") as handle:
        handle.readline()
        return handle.readline() == LAUNCHER_MARKER
    return False


def _require_storage_ancestors(paths: Paths, path: Path) -> None:
    """Every existing component between its canonical root and `path` is a real directory."""
    root = max((r for r in (paths.home, paths.data_home) if path.is_relative_to(r)), key=lambda r: len(r.parts))
    directory = root
    for part in path.relative_to(root).parts[:-1]:
        directory = directory / part
        status = _lstat(directory)
        if status is None:
            return
        if not stat.S_ISDIR(status.st_mode):
            raise BootstrapError(f"{directory}: is not a real directory; the suite does not write "
                                 "through it", install_cli.EXIT_DRIFT)


def _make_directories(paths: Paths, directory: Path, mode: int) -> None:
    try:
        install_state.make_directories(paths, directory, mode)
    except install_state.UnsafePathError as error:
        raise BootstrapError(str(error), install_cli.EXIT_DRIFT) from None


def _lstat(path: Path) -> os.stat_result | None:
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None


# ---------------------------------------------------------------- entry


def main(argv: Sequence[str], environ: Mapping[str, str], *, code_root: Path | None = None) -> int:
    """Run `argv` as an installed version or as the bootstrap, depending on where this code is."""
    root = (code_root or Path(__file__).resolve().parent.parent).resolve()
    try:
        paths = install_state.resolve_paths(environ)
    except install_state.PathConfigError as error:
        return _error(str(error), install_cli.EXIT_USAGE)
    try:
        if root.parent == paths.versions and _SHA.fullmatch(root.name):
            return run_installed(argv, environ, paths, root)
        return bootstrap(argv, environ, paths, root)
    except BootstrapError as error:
        return _error(str(error), error.exit_code)
    except OSError as error:  # raised before any transaction starts, so nothing was activated
        return _error(f"installer storage cannot be used: {error}; nothing was activated", install_cli.EXIT_USAGE)


def run_installed(argv: Sequence[str], environ: Mapping[str, str], paths: Paths, root: Path) -> int:
    """Run a command with this installed version as the journal writer.

    A mutation first sends an unfinished transaction written by another
    installer to that writer (`install_launcher.dispatch_recovery`).
    Given the bootstrap's handoff naming this revision, or with no `current`
    recorded yet (a first install that stopped after placing the CLI),
    `install` activates this version with `local` provenance; otherwise it
    keeps the recorded
    `current`.
    """
    import install_launcher  # deferred: it builds on this module

    sha = root.name
    digest = tree_digest(root)
    problem = _recorded_digest_problem(paths, sha, digest, just_exported=environ.get(HANDOFF) == sha)
    if problem is not None:
        return _error(problem, install_cli.EXIT_MANUAL)
    offered = environ.get(HANDOFF) == sha or _recorded_current(paths) is None
    version = install_cli.MaterializedVersion(sha, "local", digest) if offered else None
    writer = it.Writer(sha, digest)
    if install_launcher.is_mutating(argv):
        # An unfinished transaction of another installer goes to that exact writer first.
        try:
            code = install_launcher.dispatch_recovery(paths, writer, environ, argv=argv)
        except install_launcher.DispatchError as error:
            return _error(str(error), error.exit_code)
        if code not in (None, install_cli.EXIT_OK):
            return code
    return install_cli.run(argv, environ=environ, version=version, writer=writer)


def _recorded_digest_problem(paths: Paths, sha: str, digest: str, *, just_exported: bool) -> str | None:
    """Why the installed version `sha`, whose tree now digests to `digest`, must not run; None when it may.

    Its directory must match the digest the manifest recorded for it. A
    version the manifest does not record yet runs only as the bootstrap's
    hand-off, which exported and verified it in the same run. An
    unreadable manifest is left for the CLI to report.
    """
    try:
        manifest = install_state.read_manifest(paths)
    except install_state.StateError:
        return None
    record = manifest.versions.get(sha) if manifest is not None else None
    if record is None:
        if just_exported or manifest is None:
            return None
        return (f"installed version {sha} is not recorded in {paths.manifest}; reinstall it with "
                "`python3 scripts/install.py install` from a checkout")
    if record.digest is not None and record.digest != digest:
        return (f"{paths.version(sha)} no longer matches its recorded digest ({digest}, recorded "
                f"{record.digest}); nothing was run. Reinstall with `python3 scripts/install.py install` "
                "from a checkout of the suite")
    return None


def _recorded_current(paths: Paths) -> str | None:
    """The recorded `current`, or a placeholder when the manifest cannot be read (the CLI reports it)."""
    try:
        manifest = install_state.read_manifest(paths)
    except install_state.StateError:
        return "unreadable"
    return manifest.current if manifest is not None else None


def bootstrap(argv: Sequence[str], environ: Mapping[str, str], paths: Paths, checkout: Path) -> int:
    """Run `argv` from a suite checkout: `install` bootstraps, anything else uses the installed CLI."""
    argv, revision = _take_revision(list(argv))
    command = argv[0] if argv else None
    if command != "install":
        if revision is not None:
            raise BootstrapError("--revision applies only to install")
        installed = _installed_entry(paths)
        if installed is None:
            return install_cli.run(argv, environ=environ)  # help, usage errors, reports on no install
        return run_version(installed, argv, environ)

    if "-h" in argv or "--help" in argv:
        return install_cli.run(argv, environ=environ)
    args = install_cli.parse_args(argv)
    if args is None:
        return install_cli.run(argv, environ=environ)  # reports the usage error before anything is written
    _require_checkout(checkout)
    sha = resolve_commit(checkout, revision)
    meta_path = f"{sha}:{META_FILE}"
    meta_blob = _git(checkout, "cat-file", "blob", meta_path, check=False)
    if meta_blob.returncode != 0:
        raise BootstrapError(f"commit {sha} has no {META_FILE}; it predates the standalone installer")
    meta = parse_install_meta(meta_blob.stdout, meta_path)
    _check_state_compatible(paths, meta, sha)
    dry_run = args.dry_run
    launcher = _git(checkout, "cat-file", "blob", f"{sha}:{LAUNCHER_SOURCE}").stdout
    points = inspect_entry_points(paths, sha, launcher)  # before anything is written

    digest = materialize(paths, checkout, sha)
    version = paths.version(sha)
    launcher_source = version / LAUNCHER_SOURCE
    _note(f"exported {sha} from {checkout} (local provenance) to {version} [{digest}]")
    status = _git(checkout, "status", "--porcelain", "--untracked-files=no", "--ignore-submodules=all", check=False)
    if status.stdout.strip():
        _note("uncommitted changes in the checkout are not installed")

    if not dry_run:
        _record_export(paths, sha, digest, promote=points.replace_cli or points.replace_launcher)
        if points.create_cli:
            point_cli(paths, sha)
        if points.create_launcher:
            place_launcher(paths, launcher_source)
    code = run_version(version, argv, environ, handoff=sha)
    if not dry_run and (points.replace_cli or points.replace_launcher):
        _promote(paths, sha, digest, launcher_source, points, succeeded=code == install_cli.EXIT_OK)
    return code


def _promote(paths: Paths, sha: str, digest: str, launcher_source: Path, points: EntryPoints, *,
             succeeded: bool) -> None:
    """Point `cli` and the launcher at the bootstrapped version once it is current and verifies.

    Until then the previous CLI stays, and state keeps the promotion
    pending for the next update to finish; a failed run settles it.
    """
    import install_launcher

    writer = it.Writer(sha, digest)
    if not succeeded or not _is_current(paths, sha):
        install_launcher.settle_promotion(paths, writer, sha)
        return
    # The previous CLI also stays while any retained rollback target fails to verify for the new one.
    import install_versions

    try:
        manifest = install_state.read_manifest(paths) or install_state.empty_manifest()
        problems = install_launcher.promotion_problems(paths, manifest, sha, keep=install_versions.KEEP_PREVIOUS)
    except install_state.StateError as error:
        problems = [str(error)]
    for problem in problems:
        _note(f"the CLI stays at the previous version: {problem}")
    if problems:
        return
    if points.replace_cli:
        point_cli(paths, sha)
    if points.replace_launcher:
        place_launcher(paths, launcher_source)
    install_launcher.settle_promotion(paths, writer, sha)


def _record_export(paths: Paths, sha: str, digest: str, *, promote: bool = False) -> None:
    """Record the exported version before its installer runs, so any journal it writes names a recorded writer.

    Recovery dispatch runs only a writer the manifest records with the
    journaled digest, and an existing installation's CLI would dispatch an
    interrupted upgrade to this version. A fresh machine needs no record:
    its CLI is this version, which recovers its own journal. With a journal
    already pending, nothing is recorded here: the version's installer
    sends that journal to its own writer first. Any other failure is left
    for that installer to report. `promote` also marks the version pending
    promotion to the CLI, settled once it is promoted or has failed.
    """
    if os.path.lexists(paths.journal) or not os.path.lexists(paths.manifest):
        return
    try:
        with it.session(paths, it.Writer(sha, digest)) as tx:
            recorded = install_state.record_provenance(tx.manifest, sha, "local", digest)
            tx.record(dataclasses.replace(recorded, promotion=sha) if promote else recorded)
    except (install_state.StateError, install_state.LockHeldError, it.TransactionError, ValueError, OSError):
        pass


def _is_current(paths: Paths, sha: str) -> bool:
    try:
        manifest = install_state.read_manifest(paths)
    except install_state.StateError:
        return False
    return manifest is not None and manifest.current == sha


def _take_revision(argv: list[str]) -> tuple[list[str], str | None]:
    revision = None
    rest = []
    items = iter(argv)
    for item in items:
        if item == "--revision":
            revision = next(items, None)
            if not revision:
                raise BootstrapError("--revision needs a commit, branch or tag")
        elif item.startswith("--revision="):
            revision = item.partition("=")[2]
        else:
            rest.append(item)
    return rest, revision


def _installed_entry(paths: Paths) -> Path | None:
    """The version directory `cli` selects, when it holds an installer."""
    version = Path(os.path.realpath(paths.cli))
    if version.parent == paths.versions and (version / ENTRY_SCRIPT).is_file():
        return version
    return None


def run_version(root: Path, argv: Sequence[str], environ: Mapping[str, str], *, handoff: str | None = None) -> int:
    """Run the installer of the exported version at `root` in a fresh interpreter that writes no bytecode.

    The one way any installer runs another: the bootstrap, a handoff and
    recovery dispatch. `-E -s` keep PYTHONPATH and the user site directory
    from shadowing its modules; the script's own directory stays first on
    the import path. `handoff` names the version's own SHA when it is to
    activate itself; otherwise no handoff is passed on.
    """
    child = {k: v for k, v in environ.items() if k != HANDOFF}
    child["PYTHONDONTWRITEBYTECODE"] = "1"
    if handoff is not None:
        child[HANDOFF] = handoff
    result = subprocess.run([sys.executable, "-E", "-s", "-B", str(root / ENTRY_SCRIPT), *argv], env=child, check=False)
    return result.returncode


def _require_checkout(checkout: Path) -> None:
    if shutil.which("git") is None:
        raise BootstrapError("git is required to install from a checkout; install Git and rerun")
    result = _git(checkout, "rev-parse", "--show-toplevel", check=False)
    top = result.stdout.decode().strip()
    if result.returncode != 0 or Path(top).resolve() != checkout:
        raise BootstrapError(f"{checkout} is neither an installed version nor a Git checkout of the suite; "
                             "run scripts/install.py from a clone, or the agent-suite launcher")


def _git(repository: Path, *args: str, stdin: bytes | None = None, check: bool = True) -> subprocess.CompletedProcess:
    """Run a local Git command in `repository` under the installer's Git policy (`install_git`)."""
    result = install_git.run(args, work_tree=repository, stdin=stdin)
    if check and result.returncode != 0:
        raise BootstrapError(f"git {args[0]} failed in {repository}: {install_git.detail(result)}")
    return result


def _fsync(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _note(message: str) -> None:
    print(f"agent-suite: {message}", file=sys.stderr)


def _error(message: str, code: int) -> int:
    print(f"agent-suite: error: {message}", file=sys.stderr)
    return code
