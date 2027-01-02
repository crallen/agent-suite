"""Seed absent Claude settings and check present ones against the suite's requirements.

    requirements = install_harnesses.describe("claude", ...).settings
    report = install_settings.ensure_settings(requirements)   # install, update
    report = install_settings.check_settings(requirements)    # check: never writes
    for line in install_settings.remediation(report): ...

An absent `~/.claude/settings.json` is seeded from the suite's
`platforms/claude/settings.json.example` with mode 0600 and verified after
the write. A file, link or anything else already at that path is never
overwritten: it is read, through a link if need be, and checked for the
required deny rules and for the required hooks, each matched by event,
matcher and command. Gaps and malformed files are reported with remediation;
the caller decides the exit code (install and update succeed, `check` fails).

Reports, messages and errors name paths and the suite's own requirements,
never the contents of a settings file. Nothing here reads or writes
authentication stores.

`create_private`, `replace_private`, `digest` and `same_contents` are the
primitives a settings migration reuses: staged private writes verified after
the write, and comparison by SHA-256 digest.

A migration moves settings a legacy dotfiles package held into a local file.
`Migration.observe` records what planning saw; the transaction then writes a
private backup (`write_backup`), journals a `LiveRecord` before writing the
local file (`write_live`), and journals a `RetireRecord` before removing the
package copy. Each record's `undo` restores only while the path still holds
what the transaction wrote, so a later edit is never overwritten. Records
carry paths, modes and digests, never contents.

Standard library only, Python 3.12+.
"""

from __future__ import annotations

import contextlib
import dataclasses
import errno
import hashlib
import json
import os
import stat
import tempfile
from pathlib import Path

from install_harnesses import HookRequirement, SettingsRequirements

# A settings file is a few kilobytes; anything far larger is not one.
MAX_SETTINGS_BYTES = 4 * 1024 * 1024
PRIVATE_FILE_MODE = 0o600
PRIVATE_DIRECTORY_MODE = 0o700

# Settings states.
ABSENT = "absent"          # nothing at the destination
PRESENT = "present"        # a readable JSON object
MALFORMED = "malformed"    # readable, but not a JSON object
UNREADABLE = "unreadable"  # something is there that cannot be read as a file


# Journal record types of a settings migration.
LIVE_RECORD = "settings"
RETIRE_RECORD = "settings-retire"


class SettingsError(Exception):
    """A settings write or read failed. The message names the path, never the contents."""


@dataclasses.dataclass(frozen=True)
class SettingsReport:
    destination: Path
    seed_source: Path
    state: str
    seeded: bool = False
    missing_deny: tuple[str, ...] = ()
    missing_hooks: tuple[HookRequirement, ...] = ()

    @property
    def healthy(self) -> bool:
        return self.state == PRESENT and not self.missing_deny and not self.missing_hooks


def ensure_settings(requirements: SettingsRequirements) -> SettingsReport:
    """Seed the settings file if nothing is at its path, then check it.

    Raises `SettingsError` if a seed cannot be written and verified. A gap
    in a pre-existing file is reported, never an error.
    """
    seeded = False
    if not _occupied(requirements.destination):
        payload = _read(requirements.seed_source)
        try:
            create_private(requirements.destination, payload)
            seeded = True
        except FileExistsError:
            pass  # Something appeared since the look; it is the user's, so check it instead.
    report = check_settings(requirements)
    return dataclasses.replace(report, seeded=seeded)


def check_settings(requirements: SettingsRequirements) -> SettingsReport:
    """Report whether the settings file exists and holds every requirement. Never writes."""
    destination = requirements.destination
    base = {"destination": destination, "seed_source": requirements.seed_source}
    if not _occupied(destination):
        return SettingsReport(state=ABSENT, **base)
    try:
        raw = _read_regular(destination)
    except OSError:
        return SettingsReport(state=UNREADABLE, **base)
    try:
        settings = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        settings = None
    if not isinstance(settings, dict):
        return SettingsReport(state=MALFORMED, **base)

    deny = _list(_dict(settings.get("permissions")).get("deny"))
    present_deny = {rule for rule in deny if isinstance(rule, str)}
    present_hooks = _hooks(_dict(settings.get("hooks")))
    return SettingsReport(
        state=PRESENT,
        missing_deny=tuple(r for r in requirements.required_deny if r not in present_deny),
        missing_hooks=tuple(h for h in requirements.required_hooks if h not in present_hooks),
        **base,
    )


def remediation(report: SettingsReport) -> list[str]:
    """Lines telling the user how to close each gap. Empty when healthy."""
    path, seed = report.destination, report.seed_source
    if report.state == ABSENT:
        return [f"{path}: absent; run install to seed it from {seed}"]
    if report.state == UNREADABLE:
        return [f"{path}: cannot be read as a regular file; fix or remove it, then run install to seed it"]
    if report.state == MALFORMED:
        return [f"{path}: is not valid JSON or not a JSON object; it was left unchanged. "
                f"Fix it by hand, using {seed} as the reference"]
    lines = [f"{path}: add deny rule {rule} to permissions.deny" for rule in report.missing_deny]
    lines += [f"{path}: add the {hook.event} hook with matcher {hook.matcher!r} "
              f"and the command from {seed}" for hook in report.missing_hooks]
    if lines:
        lines.append(f"{path}: existing preferences were left unchanged; copy the entries from {seed}")
    return lines


# ---------------------------------------------------------------- migration


@dataclasses.dataclass(frozen=True)
class Migration:
    """A legacy package settings file, as planning observed it, to become a local file.

    `prior` is "missing" or "link" (with `link_text`): the destination's
    state, which a failed transaction restores exactly. `identity` is the
    package file's device and inode, rechecked before it is retired.
    """

    destination: Path
    package: Path
    prior: str
    link_text: str | None
    digest: str
    identity: tuple[int, int]
    mode: int

    @classmethod
    def observe(cls, destination: Path, package: Path, prior: str, link_text: str | None) -> Migration:
        status = _package_status(package)
        return cls(destination, package, prior, link_text, digest(package),
                   (status.st_dev, status.st_ino), stat.S_IMODE(status.st_mode))

    @property
    def prior_state(self) -> dict[str, str | None]:
        return {"kind": self.prior, "link_text": self.link_text}

    def backup(self, backups: Path, transaction: str) -> Path:
        return backups / transaction / "settings.json"

    def package_problem(self) -> str | None:
        """Why the package file is no longer the one planning saw, or None."""
        try:
            status = _package_status(self.package)
            same = (status.st_dev, status.st_ino) == self.identity and digest(self.package) == self.digest
        except SettingsError as error:
            return str(error)
        return None if same else f"{self.package}: changed since planning"

    def read_package(self) -> bytes:
        """The package file's bytes, read without following a link, if it is still the file planning saw."""
        try:
            descriptor = os.open(self.package, os.O_RDONLY | os.O_NOFOLLOW)
        except OSError as e:
            raise SettingsError(f"{self.package}: cannot be read ({e.strerror})") from None
        with os.fdopen(descriptor, "rb") as handle:
            status = os.fstat(handle.fileno())
            payload = handle.read()
        if (not stat.S_ISREG(status.st_mode) or (status.st_dev, status.st_ino) != self.identity
                or hashlib.sha256(payload).hexdigest() != self.digest):
            raise SettingsError(f"{self.package}: changed since planning")
        _check_sole_owner(self.package, status)
        return payload

    def live_problem(self) -> str | None:
        """Why the local file no longer holds exactly the migrated settings, or None."""
        return _private_problem(self.destination, self.digest)


def write_backup(path: Path, payload: bytes) -> None:
    """Write a private backup: its directory and parent mode 0700, the file 0600, verified."""
    for directory in (path.parent.parent, path.parent):
        directory.mkdir(mode=PRIVATE_DIRECTORY_MODE, parents=True, exist_ok=True)
        os.chmod(directory, PRIVATE_DIRECTORY_MODE, follow_symlinks=False)
    create_private(path, payload)
    problem = backup_problem(path, hashlib.sha256(payload).hexdigest())
    if problem:
        raise SettingsError(problem)


def backup_problem(path: Path, expected: str) -> str | None:
    """Why `path` is not a verified private backup holding `expected`, or None."""
    try:
        directory = path.parent.lstat()
    except OSError:
        return f"{path.parent}: the backup directory is missing"
    if not stat.S_ISDIR(directory.st_mode) or stat.S_IMODE(directory.st_mode) != PRIVATE_DIRECTORY_MODE:
        return f"{path.parent}: the backup directory is not a private directory"
    return _private_problem(path, expected)


def write_live(record: LiveRecord, payload: bytes) -> None:
    """Write the migrated settings in place of the recorded prior state, staged under the record's name."""
    path = Path(record.path)
    if record.before["kind"] == "missing":
        create_private(path, payload, staged=record.staged)
    else:
        replace_private(path, payload, staged=record.staged)


@dataclasses.dataclass
class LiveRecord:
    """The journaled write of migrated settings: the prior state and the digest written."""

    path: str
    before: dict[str, str | None]  # kind "missing" or "link", and link_text
    digest: str
    transaction: str = ""

    @property
    def staged(self) -> Path:
        path = Path(self.path)
        return path.parent / f".{path.name}.agent-suite-{self.transaction}.tmp"

    def to_json(self) -> dict[str, object]:
        return {"type": LIVE_RECORD, "path": self.path, "before": self.before, "digest": self.digest}

    @classmethod
    def from_json(cls, data: dict, transaction: str) -> LiveRecord:
        if not isinstance(data, dict) or data.keys() != {"type", "path", "before", "digest"}:
            raise ValueError("a settings record must be an object with type, path, before and digest")
        path, before = _absolute(data["path"]), data["before"]
        if (not isinstance(before, dict) or before.keys() != {"kind", "link_text"}
                or before["kind"] not in ("missing", "link")
                or (before["kind"] == "link") != isinstance(before["link_text"], str)):
            raise ValueError("a settings record's prior state is missing, or a link with its text")
        return cls(path, dict(before), _hex(data["digest"]), transaction)

    def undo(self, _paths: object = None) -> bool:
        """Restore the prior state. True when restored or already there; False on a conflict."""
        path = Path(self.path)
        with contextlib.suppress(FileNotFoundError):
            if not stat.S_ISDIR(os.lstat(self.staged).st_mode):
                os.unlink(self.staged)
        if not _real_parent(path):
            return False
        if _state(path) == self.before:
            return True
        if _private_problem(path, self.digest, mode=False) is not None:
            return False  # edited, removed or replaced since the write: preserve it
        if self.before["kind"] == "missing":
            os.unlink(path)
        else:
            os.symlink(self.before["link_text"], self.staged)
            os.replace(self.staged, path)
        _fsync_directory(path.parent)
        return True


@dataclasses.dataclass
class RetireRecord:
    """The journaled removal of the package copy, undone from the verified backup."""

    path: str
    backup: str
    digest: str
    mode: int
    transaction: str = ""

    def to_json(self) -> dict[str, object]:
        return {"type": RETIRE_RECORD, "path": self.path, "backup": self.backup,
                "digest": self.digest, "mode": self.mode}

    @classmethod
    def from_json(cls, data: dict, transaction: str) -> RetireRecord:
        if not isinstance(data, dict) or data.keys() != {"type", "path", "backup", "digest", "mode"}:
            raise ValueError("a settings retirement record must be an object with type, path, backup, "
                             "digest and mode")
        mode = data["mode"]
        if not isinstance(mode, int) or isinstance(mode, bool) or not 0 <= mode <= 0o7777:
            raise ValueError(f"a settings retirement record's mode is malformed: {mode!r}")
        return cls(_absolute(data["path"]), _absolute(data["backup"]), _hex(data["digest"]), mode, transaction)

    def retire(self) -> None:
        path = Path(self.path)
        os.unlink(path)
        _fsync_directory(path.parent)

    def undo(self, _paths: object = None) -> bool:
        """Put the package copy back from the backup. False when something else took its place."""
        path, backup = Path(self.path), Path(self.backup)
        if not _real_parent(path):
            return False
        if os.path.lexists(path):
            return _private_problem(path, self.digest, mode=False) is None
        if _private_problem(backup, self.digest) is not None:
            return False
        payload = backup.read_bytes()
        if hashlib.sha256(payload).hexdigest() != self.digest:
            return False
        staged = path.parent / f".{path.name}.agent-suite-{self.transaction}.tmp"
        with contextlib.suppress(FileNotFoundError):
            os.unlink(staged)
        _write_staged(staged, payload, self.mode)
        try:
            os.link(staged, path, follow_symlinks=False)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(staged)
        _fsync_directory(path.parent)
        return True


# ---------------------------------------------------------------- private writes

def create_private(path: Path, payload: bytes, *, staged: Path | None = None) -> None:
    """Write `payload` to `path` with mode 0600, only if nothing is there.

    The bytes are staged in the same directory and hard-linked into place,
    so the file appears whole or not at all, and an entry of any kind at
    `path`, a dangling link included, raises `FileExistsError` and stays.
    The result is verified after the write. `staged` names the staging
    file, so a journal can discard it after an interruption.
    """
    staged = _stage(path, payload, staged)
    try:
        os.link(staged, path, follow_symlinks=False)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(staged)
    _fsync_directory(path.parent)
    _verify(path, payload)


def replace_private(path: Path, payload: bytes, *, staged: Path | None = None) -> None:
    """Atomically replace `path` with a 0600 regular file holding `payload`, then verify it.

    A link at `path` is replaced, never written through.
    """
    staged = _stage(path, payload, staged)
    try:
        os.replace(staged, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(staged)
        raise
    _fsync_directory(path.parent)
    _verify(path, payload)


def digest(path: Path) -> str:
    """SHA-256 of the file's bytes, following links. Safe to record or compare."""
    return hashlib.sha256(_read(path)).hexdigest()


def same_contents(a: Path, b: Path) -> bool:
    return digest(a) == digest(b)


# ----------------------------------------------------------------- helpers

def _occupied(path: Path) -> bool:
    return os.path.lexists(path)


def _read(path: Path) -> bytes:
    try:
        return _read_regular(path)
    except OSError as e:
        raise SettingsError(f"{path}: cannot be read ({e.strerror})") from None


def _read_regular(path: Path) -> bytes:
    """The bytes of the regular file at `path`, through a link, never blocking on a FIFO or device.

    Raises OSError for anything else, or a file over MAX_SETTINGS_BYTES.
    """
    if not stat.S_ISREG(os.stat(path).st_mode):
        raise OSError(errno.EINVAL, "not a regular file", str(path))
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | getattr(os, "O_NOCTTY", 0))
    with os.fdopen(descriptor, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):  # swapped since the stat
            raise OSError(errno.EINVAL, "not a regular file", str(path))
        raw = handle.read(MAX_SETTINGS_BYTES + 1)
    if len(raw) > MAX_SETTINGS_BYTES:
        raise OSError(errno.EFBIG, "larger than a settings file can be", str(path))
    return raw


def _stage(path: Path, payload: bytes, name: Path | None = None) -> str:
    path.parent.mkdir(mode=PRIVATE_DIRECTORY_MODE, parents=True, exist_ok=True)
    if name is not None:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(name)
        _write_staged(name, payload, PRIVATE_FILE_MODE)
        return str(name)
    descriptor, staged = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "wb") as handle:
            os.fchmod(handle.fileno(), PRIVATE_FILE_MODE)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(staged)
        raise
    return staged


def _write_staged(path: Path, payload: bytes, mode: int) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            os.fchmod(handle.fileno(), mode)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)
        raise


def _regular(path: Path) -> os.stat_result:
    try:
        status = path.lstat()
    except OSError as e:
        raise SettingsError(f"{path}: cannot be inspected ({e.strerror})") from None
    if not stat.S_ISREG(status.st_mode):
        raise SettingsError(f"{path}: is not a regular file")
    return status


def _package_status(path: Path) -> os.stat_result:
    """`path`'s status if it is a regular file only the user owns and no other name shares."""
    status = _regular(path)
    _check_sole_owner(path, status)
    return status


def _check_sole_owner(path: Path, status: os.stat_result) -> None:
    # A hard link would copy another file's contents into the local settings
    # and retire the shared inode into the backups.
    if status.st_nlink != 1:
        raise SettingsError(f"{path}: is a hard link shared with {status.st_nlink - 1} other name(s); "
                            "replace it with a plain copy")
    if status.st_uid != os.getuid():
        raise SettingsError(f"{path}: is not owned by the current user")


def package_problem(path: Path) -> str | None:
    """Why the legacy package settings file at `path` cannot be migrated, or None."""
    try:
        _package_status(path)
    except SettingsError as error:
        return str(error)
    return None


def _private_problem(path: Path, expected: str, *, mode: bool = True) -> str | None:
    """Why `path` is not a regular file holding `expected` (with mode 0600 when `mode`), or None."""
    try:
        status = _regular(path)
        if mode and stat.S_IMODE(status.st_mode) != PRIVATE_FILE_MODE:
            return f"{path}: is not a private file"
        if digest(path) != expected:
            return f"{path}: contents changed"
    except SettingsError as error:
        return str(error)
    return None


def _state(path: Path) -> dict[str, str | None]:
    try:
        mode = os.lstat(path).st_mode
    except (FileNotFoundError, NotADirectoryError):
        return {"kind": "missing", "link_text": None}
    if stat.S_ISLNK(mode):
        return {"kind": "link", "link_text": os.readlink(path)}
    return {"kind": "file" if stat.S_ISREG(mode) else "other", "link_text": None}


def _real_parent(path: Path) -> bool:
    parent = str(path.parent)
    return os.path.realpath(parent) == parent and os.path.isdir(parent)


def _absolute(value: object) -> str:
    if not isinstance(value, str) or not os.path.isabs(value) or os.path.normpath(value) != value:
        raise ValueError(f"a settings record path must be absolute and normalized, got {value!r}")
    return value


def _hex(value: object) -> str:
    if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        raise ValueError("a settings record digest must be 64 lowercase hex characters")
    return value


def _verify(path: Path, payload: bytes) -> None:
    try:
        status = path.lstat()
    except OSError as e:
        raise SettingsError(f"{path}: missing after the write ({e.strerror})") from None
    if not stat.S_ISREG(status.st_mode):
        raise SettingsError(f"{path}: is not a regular file after the write")
    if stat.S_IMODE(status.st_mode) != PRIVATE_FILE_MODE:
        raise SettingsError(f"{path}: has mode {stat.S_IMODE(status.st_mode):o} after the write, expected 600")
    if digest(path) != hashlib.sha256(payload).hexdigest():
        raise SettingsError(f"{path}: contents differ from what was written")


def _fsync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value: object) -> list:
    return value if isinstance(value, list) else []


def _hooks(events: dict) -> set[HookRequirement]:
    """Every (event, matcher, command) the settings configure, skipping malformed parts."""
    found = set()
    for event, groups in events.items():
        for group in _list(groups):
            group = _dict(group)
            matcher = group.get("matcher", "")
            if not isinstance(matcher, str):
                continue
            for handler in _list(group.get("hooks")):
                command = _dict(handler).get("command")
                if isinstance(command, str):
                    found.add(HookRequirement(event, matcher, command))
    return found
