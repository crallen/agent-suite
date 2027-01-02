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


# ---------------------------------------------------------------- private writes

def create_private(path: Path, payload: bytes) -> None:
    """Write `payload` to `path` with mode 0600, only if nothing is there.

    The bytes are staged in the same directory and hard-linked into place,
    so the file appears whole or not at all, and an entry of any kind at
    `path`, a dangling link included, raises `FileExistsError` and stays.
    The result is verified after the write.
    """
    staged = _stage(path, payload)
    try:
        os.link(staged, path, follow_symlinks=False)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(staged)
    _fsync_directory(path.parent)
    _verify(path, payload)


def replace_private(path: Path, payload: bytes) -> None:
    """Atomically replace `path` with a 0600 regular file holding `payload`, then verify it.

    A link at `path` is replaced, never written through.
    """
    staged = _stage(path, payload)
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


def _stage(path: Path, payload: bytes) -> str:
    path.parent.mkdir(mode=PRIVATE_DIRECTORY_MODE, parents=True, exist_ok=True)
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
