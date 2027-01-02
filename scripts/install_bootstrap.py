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
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

import install_cli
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
_GIT_ENVIRONMENT = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_CEILING_DIRECTORIES")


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
    """The runtime inputs of commit `sha`, in path order, with every internal link checked."""
    output = _git(repository, "ls-tree", "-r", "-z", "--full-tree", sha).stdout
    entries = []
    for record in filter(None, output.split(b"\0")):
        header, _, raw_path = record.partition(b"\t")
        mode, kind, oid = header.decode().split(" ")
        path = raw_path.decode("utf-8", "surrogateescape")
        if not is_runtime_input(path):
            continue
        if kind != "blob" or mode not in (FILE_MODE, EXECUTABLE_MODE, LINK_MODE):
            raise BootstrapError(f"{path}: a {kind} (mode {mode}) cannot be exported")
        entries.append(TreeEntry(mode, oid, path))
    entries.sort(key=lambda e: e.path)
    missing = sorted({META_FILE, LAUNCHER_SOURCE, ENTRY_SCRIPT} - {e.path for e in entries})
    if missing:
        raise BootstrapError(f"commit {sha} lacks {', '.join(missing)}; it predates the standalone installer")
    return entries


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
    """Every exported link must be relative and reach an exported path."""
    files = {e.path for e in entries}
    directories = {posixpath.dirname(p) for p in files}
    for directory in list(directories):
        while directory:
            directory = posixpath.dirname(directory)
            directories.add(directory)
    for entry in entries:
        if entry.mode != LINK_MODE:
            continue
        text = contents[entry.path].decode("utf-8", "surrogateescape")
        target = posixpath.normpath(posixpath.join(posixpath.dirname(entry.path), text))
        if posixpath.isabs(text) or target.startswith("../") or target == ".." or \
                (target not in files and target not in directories):
            raise BootstrapError(f"{entry.path}: link {text!r} does not reach an exported path",
                                 install_cli.EXIT_DRIFT)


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
    try:
        data = json.loads(paths.manifest.read_bytes())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    version = data.get("schema_version") if isinstance(data, dict) else None
    return version if type(version) is int else None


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
    paths.versions.mkdir(mode=0o755, parents=True, exist_ok=True)
    staging = paths.versions / f".staging-{sha}-{secrets.token_hex(8)}"
    try:
        os.mkdir(staging, 0o700)
        _write_tree(staging, entries, contents)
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
    request = b"".join(e.oid.encode() + b"\n" for e in entries)
    output = _git(repository, "cat-file", "--batch", stdin=request).stdout
    contents, offset = {}, 0
    for entry in entries:
        end = output.index(b"\n", offset)
        oid, kind, size = output[offset:end].decode().split(" ")
        body = output[end + 1:end + 1 + int(size)]
        offset = end + 2 + int(size)
        if oid != entry.oid or kind != "blob" or _blob_id(body) != entry.oid:
            raise BootstrapError(f"{entry.path}: object {entry.oid} does not verify", install_cli.EXIT_DRIFT)
        contents[entry.path] = body
    return contents


def _write_tree(root: Path, entries: Sequence[TreeEntry], contents: Mapping[str, bytes]) -> None:
    for entry in entries:
        path = root / entry.path
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        body = contents[entry.path]
        if entry.mode == LINK_MODE:
            os.symlink(os.fsdecode(body), path)
            continue
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(path, 0o700 if entry.mode == EXECUTABLE_MODE else 0o600)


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
    paths.launcher.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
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
    paths.data.mkdir(mode=0o700, parents=True, exist_ok=True)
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
    if root.parent == paths.versions and _SHA.fullmatch(root.name):
        return run_installed(argv, environ, paths, root)
    try:
        return bootstrap(argv, environ, paths, root)
    except BootstrapError as error:
        return _error(str(error), error.exit_code)


def run_installed(argv: Sequence[str], environ: Mapping[str, str], paths: Paths, root: Path) -> int:
    """Run a command with this installed version as the journal writer.

    A mutation first sends an unfinished transaction written by another
    installer to that writer (`install_launcher.dispatch_recovery`).
    Given the bootstrap's handoff naming this revision, `install` activates
    this version with `local` provenance; otherwise it keeps the recorded
    `current`.
    """
    import install_launcher  # deferred: it builds on this module

    sha = root.name
    digest = tree_digest(root)
    version = install_cli.MaterializedVersion(sha, "local", digest) if environ.get(HANDOFF) == sha else None
    writer = it.Writer(sha, digest)
    if install_launcher.is_mutating(argv):
        # An unfinished transaction of another installer goes to that exact writer first.
        try:
            code = install_launcher.dispatch_recovery(paths, writer, environ)
        except install_launcher.DispatchError as error:
            return _error(str(error), error.exit_code)
        if code not in (None, install_cli.EXIT_OK):
            return code
    return install_cli.run(argv, environ=environ, version=version, writer=writer)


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
        return _run_version(installed, argv, {k: v for k, v in environ.items() if k != HANDOFF})

    if "-h" in argv or "--help" in argv:
        return install_cli.run(argv, environ=environ)
    _require_checkout(checkout)
    sha = resolve_commit(checkout, revision)
    meta_path = f"{sha}:{META_FILE}"
    meta_blob = _git(checkout, "cat-file", "blob", meta_path, check=False)
    if meta_blob.returncode != 0:
        raise BootstrapError(f"commit {sha} has no {META_FILE}; it predates the standalone installer")
    meta = parse_install_meta(meta_blob.stdout, meta_path)
    _check_state_compatible(paths, meta, sha)
    dry_run = "--dry-run" in argv
    launcher = _git(checkout, "cat-file", "blob", f"{sha}:{LAUNCHER_SOURCE}").stdout
    points = inspect_entry_points(paths, sha, launcher)  # before anything is written

    digest = materialize(paths, checkout, sha)
    version = paths.version(sha)
    launcher_source = version / LAUNCHER_SOURCE
    _note(f"exported {sha} from {checkout} (local provenance) to {version} [{digest}]")
    if _git(checkout, "status", "--porcelain", "--untracked-files=no", check=False).stdout.strip():
        _note("uncommitted changes in the checkout are not installed")

    if not dry_run:
        if points.create_cli:
            point_cli(paths, sha)
        if points.create_launcher:
            place_launcher(paths, launcher_source)
    code = _run_version(version / ENTRY_SCRIPT, argv, {**environ, HANDOFF: sha})
    if code == install_cli.EXIT_OK and not dry_run and (points.replace_cli or points.replace_launcher):
        # The previous CLI stays until the new version has installed and verified, and
        # until every retained rollback target verifies for the new one.
        import install_launcher
        import install_versions

        try:
            manifest = install_state.read_manifest(paths) or install_state.empty_manifest()
            problems = install_launcher.promotion_problems(paths, manifest, sha, keep=install_versions.KEEP_PREVIOUS)
        except install_state.StateError as error:
            problems = [str(error)]
        for problem in problems:
            _note(f"the CLI stays at the previous version: {problem}")
        if problems:
            return code
        if points.replace_cli:
            point_cli(paths, sha)
        if points.replace_launcher:
            place_launcher(paths, launcher_source)
    return code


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
    version = Path(os.path.realpath(paths.cli))
    entry = version / ENTRY_SCRIPT
    if version.parent == paths.versions and entry.is_file():
        return entry
    return None


def _run_version(entry: Path, argv: Sequence[str], environ: Mapping[str, str]) -> int:
    """Run an exported installer in a fresh interpreter that writes no bytecode."""
    child = {**environ, "PYTHONDONTWRITEBYTECODE": "1"}
    result = subprocess.run([sys.executable, "-B", str(entry), *argv], env=child, check=False)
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
    environ = {k: v for k, v in os.environ.items() if k not in _GIT_ENVIRONMENT}
    result = subprocess.run(["git", "-C", str(repository), *args], input=stdin, capture_output=True,
                            env=environ, check=False)
    if check and result.returncode != 0:
        detail = result.stderr.decode(errors="replace").strip()
        raise BootstrapError(f"git {args[0]} failed in {repository}: {detail}")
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
