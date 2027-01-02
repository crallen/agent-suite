"""Installer storage locations, the ownership manifest, the operation lock and atomic state writes.

Standard library only, Python 3.12+.

    paths = install_state.resolve_paths(os.environ)
    with install_state.operation_lock(paths):
        manifest = install_state.read_manifest(paths) or install_state.empty_manifest()
        install_state.write_manifest(paths, manifest)

`resolve_paths` canonicalizes HOME and each XDG root once; every other
location derives from those roots. `read_manifest` returns None when no
manifest exists and raises `StateError` for anything it cannot read exactly:
malformed JSON, a wrong shape, or a schema version outside
`READABLE_SCHEMAS` (`IncompatibleStateError`). It never guesses.

Schema 2 records every retained version's tree digest. Schema 1, written by
the first standalone installer, recorded provenance alone; it reads with
each missing digest as None, and `write_manifest` only ever writes schema 2,
so a manifest with an unknown digest cannot be written. The transaction
session migrates schema 1 once, under the lock (`install_transaction`).
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime
import errno
import fcntl
import json
import os
import re
import stat
import tempfile
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any, Literal

STATE_SCHEMA_VERSION = 2  # the schema this installer writes
READABLE_SCHEMAS = (1, 2)

HARNESSES = ("claude", "codex", "antigravity")
# A link's type records what its resolved target must be, so verification
# checks the same thing the plan does; a directory is a real one the suite created.
FILE_LINK = "file-link"
DIRECTORY_LINK = "directory-link"
DIRECTORY = "directory"
LINK_TYPES = (FILE_LINK, DIRECTORY_LINK)
ENTRY_TYPES = (*LINK_TYPES, DIRECTORY)
ORIGINS = ("created", "adopted")
PROVENANCES = ("upstream", "local")
MODES = ("stable", "development")

_SHA = re.compile(r"[0-9a-f]{40}")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


class StateError(Exception):
    """Installer state that cannot be read or trusted; stop before mutating."""


class IncompatibleStateError(StateError):
    """A manifest whose schema version this installer does not read."""

    def __init__(self, path: Path, found: object) -> None:
        self.path = path
        self.found = found
        super().__init__(
            f"{path}: state schema version {found!r} is not supported "
            f"(this installer reads versions {', '.join(map(str, READABLE_SCHEMAS))})")


class PathConfigError(Exception):
    """HOME is missing or unusable, so no storage location can be derived."""


class LockHeldError(Exception):
    """Another installer operation holds the operation lock."""


class UnsafePathError(Exception):
    """A storage ancestor is not a real directory, so the suite does not write through it."""


# ---------------------------------------------------------------- locations


@dataclasses.dataclass(frozen=True)
class Paths:
    """Canonical storage roots and the installer locations derived from them."""

    home: Path
    data_home: Path
    state_home: Path
    cache_home: Path

    @property
    def launcher(self) -> Path:
        return self.home / ".local" / "bin" / "agent-suite"

    @property
    def data(self) -> Path:
        return self.data_home / "agent-suite"

    @property
    def versions(self) -> Path:
        return self.data / "versions"

    def version(self, sha: str) -> Path:
        _require_sha(sha, "version")
        return self.versions / sha

    @property
    def current(self) -> Path:
        return self.data / "current"

    @property
    def cli(self) -> Path:
        return self.data / "cli"

    @property
    def active(self) -> Path:
        return self.data / "active"

    def active_link(self, harness: str) -> Path:
        _require_harness(harness, "harness")
        return self.active / harness

    @property
    def state(self) -> Path:
        return self.state_home / "agent-suite"

    @property
    def manifest(self) -> Path:
        return self.state / "manifest.json"

    @property
    def lock(self) -> Path:
        return self.state / "lock"

    @property
    def journal(self) -> Path:
        return self.state / "journal.json"

    @property
    def backups(self) -> Path:
        return self.state / "backups"

    @property
    def cache(self) -> Path:
        return self.cache_home / "agent-suite"


def resolve_paths(environ: Mapping[str, str]) -> Paths:
    """Derive installer locations from HOME and the XDG variables in `environ`.

    An XDG variable counts only when absolute; an unset, empty or relative
    one falls back to its default under HOME. Each root is canonicalized once,
    resolving symlinks in its own components (macOS `/var`, a symlinked
    `/home`), so later ancestor checks only judge components below it.
    """
    raw_home = environ.get("HOME", "")
    if not raw_home or not os.path.isabs(raw_home):
        raise PathConfigError(f"HOME must be an absolute path, got {raw_home!r}")
    home = Path(os.path.realpath(raw_home))

    def root(variable: str, default: Path) -> Path:
        value = environ.get(variable, "")
        chosen = Path(value) if value and os.path.isabs(value) else default
        return Path(os.path.realpath(chosen))

    return Paths(
        home=home,
        data_home=root("XDG_DATA_HOME", home / ".local" / "share"),
        state_home=root("XDG_STATE_HOME", home / ".local" / "state"),
        cache_home=root("XDG_CACHE_HOME", home / ".cache"),
    )


# ---------------------------------------------------------------- manifest


@dataclasses.dataclass(frozen=True)
class Source:
    """Where a managed entry's content comes from: a retained revision or a development checkout."""

    kind: Literal["revision", "development"]
    value: str  # a 40-character SHA, or an absolute checkout path


@dataclasses.dataclass(frozen=True)
class Entry:
    """One suite-owned destination, with what is needed to verify it before touching it."""

    destination: str
    harness: str
    entry_type: Literal["file-link", "directory-link", "directory"]
    link_target: str | None  # the literal symlink text; None for a directory
    resolved_target: str | None  # the fully resolved path the link must reach
    source: Source
    origin: Literal["created", "adopted"]


@dataclasses.dataclass(frozen=True)
class VersionRecord:
    """One retained version, keyed by SHA in the manifest: its provenance and tree digest.

    The digest is `install_bootstrap.tree_digest` of the sealed directory,
    recorded when the version is materialized, so offline rollback and
    pruning can verify the directory without Git.
    """

    provenance: Literal["upstream", "local"]
    digest: str | None  # "sha256:<64 hex>"; None only as read from a schema 1 manifest


@dataclasses.dataclass(frozen=True)
class HarnessRecord:
    """An installed harness's mode; development carries its override checkout."""

    mode: Literal["stable", "development"]
    source: str | None = None


@dataclasses.dataclass(frozen=True)
class Activation:
    """One successful stable activation, oldest first in the history."""

    revision: str
    activated_at: str  # ISO 8601 with a UTC offset


@dataclasses.dataclass(frozen=True)
class Manifest:
    entries: tuple[Entry, ...] = ()
    versions: Mapping[str, VersionRecord] = dataclasses.field(default_factory=dict)
    harnesses: Mapping[str, HarnessRecord] = dataclasses.field(default_factory=dict)
    current: str | None = None
    history: tuple[Activation, ...] = ()
    # A version handed an operation whose installer is not yet the CLI: kept from pruning,
    # and the only version a later update may promote to the CLI. Schema 2 only.
    promotion: str | None = None


def empty_manifest() -> Manifest:
    return Manifest()


def record_provenance(manifest: Manifest, sha: str, provenance: str, digest: str) -> Manifest:
    """`manifest` with version `sha` recorded at `provenance` with its tree `digest`.

    `upstream` is never downgraded to `local`; an unchanged record returns
    `manifest` itself. A SHA names one tree, so a digest that differs from
    the recorded one means the directory changed, and raises ValueError.
    """
    _require_sha(sha, "version")
    if provenance not in PROVENANCES:
        raise ValueError(f"unknown provenance {provenance!r}")
    try:
        _digest(digest, f"versions[{sha}].digest")
    except _Malformed as error:
        raise ValueError(str(error)) from None
    recorded = manifest.versions.get(sha)
    if recorded is not None:
        if recorded.digest != digest:
            raise ValueError(f"version {sha} has digest {digest}, but {recorded.digest} is recorded")
        if recorded.provenance == "upstream" or provenance == "local":
            return manifest
    return dataclasses.replace(manifest, versions={**manifest.versions, sha: VersionRecord(provenance, digest)})


def previous_activation(manifest: Manifest) -> str | None:
    """The most recent successful stable activation other than `current`, or None."""
    for activation in reversed(manifest.history):
        if activation.revision != manifest.current:
            return activation.revision
    return None


def retained_activations(manifest: Manifest, previous: int) -> tuple[str, ...]:
    """`current` and the `previous` most recent other revisions in the history, newest first."""
    kept = [manifest.current] if manifest.current is not None else []
    for activation in reversed(manifest.history):
        if len(kept) >= previous + (manifest.current is not None):
            break
        if activation.revision not in kept:
            kept.append(activation.revision)
    return tuple(kept)


def state_schema(paths: Paths) -> int | None:
    """The schema version the recorded manifest declares; None without one or when it cannot be read."""
    try:
        data = json.loads(paths.manifest.read_bytes())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    version = data.get("schema_version") if isinstance(data, dict) else None
    return version if type(version) is int else None


def read_manifest(paths: Paths) -> Manifest | None:
    """The recorded manifest, or None when none exists. Raises StateError otherwise."""
    path = paths.manifest
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise StateError(f"{path}: cannot read state: {error}") from error
    try:
        data = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise StateError(f"{path}: state is not valid JSON: {error}") from error
    return manifest_from_json(data, path)


def write_manifest(paths: Paths, manifest: Manifest) -> None:
    """Validate and atomically replace the manifest."""
    data = manifest_to_json(manifest)
    manifest_from_json(data, paths.manifest)  # never write what cannot be read back
    atomic_write_json(paths.manifest, data)


def manifest_to_json(manifest: Manifest) -> dict[str, Any]:
    return {
        "schema_version": STATE_SCHEMA_VERSION,
        "entries": [
            {
                "destination": e.destination,
                "harness": e.harness,
                "entry_type": e.entry_type,
                "link_target": e.link_target,
                "resolved_target": e.resolved_target,
                "source": {"kind": e.source.kind, "value": e.source.value},
                "origin": e.origin,
            }
            for e in sorted(manifest.entries, key=lambda e: e.destination)
        ],
        "versions": {sha: {"provenance": v.provenance, "digest": v.digest}
                     for sha, v in sorted(manifest.versions.items())},
        "harnesses": {name: {"mode": h.mode, "source": h.source} for name, h in sorted(manifest.harnesses.items())},
        "current": manifest.current,
        "history": [{"revision": a.revision, "activated_at": a.activated_at} for a in manifest.history],
        "promotion": manifest.promotion,
    }


def manifest_from_json(data: object, path: Path) -> Manifest:
    """Parse a manifest document exactly; anything unexpected raises StateError naming `path`."""
    if not isinstance(data, dict):
        raise StateError(f"{path}: state must be a JSON object")
    version = data.get("schema_version")
    if type(version) is not int or version not in READABLE_SCHEMAS:
        raise IncompatibleStateError(path, version)
    try:
        return _parse_manifest(data, version)
    except _Malformed as error:
        raise StateError(f"{path}: malformed state: {error}") from None


class _Malformed(Exception):
    pass


def _parse_manifest(data: dict[str, Any], schema: int = STATE_SCHEMA_VERSION) -> Manifest:
    keys = {"schema_version", "entries", "versions", "harnesses", "current", "history"}
    _keys(data, keys if schema == 1 else keys | {"promotion"}, "manifest")

    versions: dict[str, VersionRecord] = {}
    for sha, record in _mapping(data["versions"], "versions").items():
        _sha(sha, f"versions key {sha!r}")
        if schema == 1 and isinstance(record, dict) and "digest" not in record:
            record = {**record, "digest": None}  # schema 1 recorded no digest: unknown until migrated
        record = _object(record, {"provenance", "digest"}, f"versions[{sha}]")
        digest = record["digest"]
        versions[sha] = VersionRecord(_choice(record["provenance"], PROVENANCES, f"versions[{sha}].provenance"),
                                      None if digest is None and schema == 1
                                      else _digest(digest, f"versions[{sha}].digest"))

    harnesses: dict[str, HarnessRecord] = {}
    for name, record in _mapping(data["harnesses"], "harnesses").items():
        _choice(name, HARNESSES, f"harnesses key {name!r}")
        record = _object(record, {"mode", "source"}, f"harnesses[{name}]")
        mode = _choice(record["mode"], MODES, f"harnesses[{name}].mode")
        source = record["source"]
        if mode == "development":
            _absolute(source, f"harnesses[{name}].source")
        elif source is not None:
            raise _Malformed(f"harnesses[{name}].source must be null in stable mode")
        harnesses[name] = HarnessRecord(mode, source)

    entries: list[Entry] = []
    seen: set[str] = set()
    for index, record in enumerate(_list(data["entries"], "entries")):
        where = f"entries[{index}]"
        record = _object(record, {"destination", "harness", "entry_type", "link_target",
                                  "resolved_target", "source", "origin"}, where)
        destination = _absolute(record["destination"], f"{where}.destination")
        if destination in seen:
            raise _Malformed(f"{where}.destination {destination!r} is recorded twice")
        seen.add(destination)
        entry_type = _choice(record["entry_type"], ENTRY_TYPES, f"{where}.entry_type")
        link_target, resolved = record["link_target"], record["resolved_target"]
        if entry_type in LINK_TYPES:
            if not isinstance(link_target, str) or not link_target:
                raise _Malformed(f"{where}.link_target must be a non-empty string")
            _absolute(resolved, f"{where}.resolved_target")
        elif link_target is not None or resolved is not None:
            raise _Malformed(f"{where}: a directory entry has no link targets")
        source = _object(record["source"], {"kind", "value"}, f"{where}.source")
        kind = _choice(source["kind"], ("revision", "development"), f"{where}.source.kind")
        if kind == "revision":
            _sha(source["value"], f"{where}.source.value")
        else:
            _absolute(source["value"], f"{where}.source.value")
        entries.append(Entry(
            destination=destination,
            harness=_choice(record["harness"], HARNESSES, f"{where}.harness"),
            entry_type=entry_type,
            link_target=link_target,
            resolved_target=resolved,
            source=Source(kind, source["value"]),
            origin=_choice(record["origin"], ORIGINS, f"{where}.origin"),
        ))

    current = data["current"]
    if current is not None:
        _sha(current, "current")
        if current not in versions:
            raise _Malformed(f"current {current} is not a retained version")

    history: list[Activation] = []
    for index, record in enumerate(_list(data["history"], "history")):
        record = _object(record, {"revision", "activated_at"}, f"history[{index}]")
        history.append(Activation(
            _sha(record["revision"], f"history[{index}].revision"),
            _timestamp(record["activated_at"], f"history[{index}].activated_at"),
        ))

    promotion = data.get("promotion")
    if promotion is not None:
        _sha(promotion, "promotion")
        if promotion not in versions:
            raise _Malformed(f"promotion {promotion} is not a retained version")

    return Manifest(tuple(entries), versions, harnesses, current, tuple(history), promotion)


def _keys(record: dict[str, Any], expected: set[str], where: str) -> None:
    missing, unknown = expected - record.keys(), record.keys() - expected
    if missing:
        raise _Malformed(f"{where} is missing {', '.join(sorted(missing))}")
    if unknown:
        raise _Malformed(f"{where} has unknown fields {', '.join(sorted(unknown))}")


def _object(value: object, expected: set[str], where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _Malformed(f"{where} must be an object")
    _keys(value, expected, where)
    return value


def _mapping(value: object, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _Malformed(f"{where} must be an object")
    return value


def _list(value: object, where: str) -> list[Any]:
    if not isinstance(value, list):
        raise _Malformed(f"{where} must be a list")
    return value


def _choice(value: object, allowed: tuple[str, ...], where: str) -> Any:
    if value not in allowed or not isinstance(value, str):
        raise _Malformed(f"{where} must be one of {', '.join(allowed)}, got {value!r}")
    return value


def _sha(value: object, where: str) -> str:
    if not isinstance(value, str) or not _SHA.fullmatch(value):
        raise _Malformed(f"{where} must be a full 40-character lowercase commit ID, got {value!r}")
    return value


def _digest(value: object, where: str) -> str:
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise _Malformed(f"{where} must be a tree digest sha256:<64 lowercase hex>, got {value!r}")
    return value


def _absolute(value: object, where: str) -> str:
    if not isinstance(value, str) or not os.path.isabs(value) or os.path.normpath(value) != value:
        raise _Malformed(f"{where} must be a normalized absolute path, got {value!r}")
    return value


def _timestamp(value: object, where: str) -> str:
    try:
        parsed = datetime.datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        parsed = None
    if parsed is None or parsed.tzinfo is None:
        raise _Malformed(f"{where} must be an ISO 8601 timestamp with an offset, got {value!r}")
    return value


def _require_sha(value: str, where: str) -> None:
    try:
        _sha(value, where)
    except _Malformed as error:
        raise ValueError(str(error)) from None


def _require_harness(value: str, where: str) -> None:
    try:
        _choice(value, HARNESSES, where)
    except _Malformed as error:
        raise ValueError(str(error)) from None


# ---------------------------------------------------------------- writes and locking


def make_directories(paths: Paths, directory: Path, mode: int = 0o700) -> None:
    """Create `directory` and its missing ancestors one component at a time, never through a link.

    Components below the deepest existing storage root (HOME or an XDG
    root) are created or checked in order, each with `lstat`, so a link
    planted anywhere on the way raises `UnsafePathError` instead of being
    followed.
    """
    roots = sorted({paths.home, paths.data_home, paths.state_home, paths.cache_home},
                   key=lambda r: len(r.parts), reverse=True)
    candidates = [r for r in roots if directory.is_relative_to(r)]
    if not candidates or os.path.normpath(directory) != str(directory):
        raise UnsafePathError(f"{directory}: is outside the installer's storage roots")
    root = next((r for r in candidates if os.path.isdir(r) and not os.path.islink(r)), None)
    if root is None:  # a configured root outside HOME that does not exist yet
        root = candidates[-1]
        os.makedirs(root, mode=mode, exist_ok=True)
    current = root
    for part in directory.relative_to(root).parts:
        current = current / part
        with contextlib.suppress(FileExistsError):
            os.mkdir(current, mode)
        if not stat.S_ISDIR(os.lstat(current).st_mode):
            raise UnsafePathError(f"{current}: is not a real directory; the suite does not write through it")


def atomic_write_json(path: Path, data: object) -> None:
    """Serialize `data` and atomically replace `path` with it."""
    atomic_write_bytes(path, (json.dumps(data, indent=2, sort_keys=True) + "\n").encode())


def atomic_write_bytes(path: Path, payload: bytes) -> None:
    """Replace `path` so readers see the old bytes or the new ones, never a mix.

    Writes a private temporary file in the same directory (so the rename
    stays on one filesystem), fsyncs it, renames it over `path`, then
    fsyncs the directory so the rename survives a crash.
    """
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise
    _fsync_directory(path.parent)


def _fsync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


@contextlib.contextmanager
def operation_lock(paths: Paths) -> Iterator[None]:
    """Hold the installer's exclusive operation lock, or raise LockHeldError at once.

    The lock is an advisory `flock` on a persistent file, so the kernel drops
    it when the holder exits, even after a crash; a leftover file never
    blocks the next operation. Only mutating operations take it.
    """
    paths.state.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(paths.lock, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                raise LockHeldError(f"another agent-suite operation holds {paths.lock}") from None
            raise
        os.ftruncate(descriptor, 0)
        os.write(descriptor, f"{os.getpid()}\n".encode())
        yield
    finally:
        os.close(descriptor)
