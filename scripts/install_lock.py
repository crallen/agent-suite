#!/usr/bin/env python3
"""The suite pin: validate `agent-suite.lock` and replace it under a transaction journal.

    pin = install_lock.read_pin(Path("agent-suite.lock"))      # a pin file on disk
    pin = install_lock.parse_pin(staged_text, "index")          # a staged blob, offline
    install_lock.require_trusted(pin.revision, provenance)      # before a --lock-file write or accept

    change = install_lock.plan_change(lock_path, new_pin)       # observe before the transaction
    tx.apply(plan, pin=change)                                  # install_transaction journals it

A pin is JSON with exactly `version` (the integer 1), `repository` (the
approved repository URL) and `revision` (a full 40-character lowercase commit
ID). Nothing here fetches or executes anything: the checks run before any of
that, and a dotfiles pre-commit hook runs them offline on the staged blob:

    git show :agent-suite.lock | python3 install_lock.py validate -

A pin change is a journal record of type "pin". It records the lock file's
absolute path, the digest and text it held before (or its explicit absence)
and the digest and text it is to hold. Applying rechecks the path and the
original value, stages the new bytes beside the file and renames them into
place. Undoing leaves an already-restored value alone and restores only while
the same regular file still holds the value the transaction wrote; any other
edit, removal, branch switch or redirection is a conflict the caller reports
with exit 4, preserving the file and the journal.

Standalone by design: standard library only, Python 3.12+, and no imports from
the rest of the installer, so the hook can load this one file before anything
is installed.
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import os
import re
import stat
import sys
from pathlib import Path
from typing import Any

PIN_VERSION = 1
APPROVED_REPOSITORY = "https://github.com/crallen/agent-suite.git"
PIN_RECORD = "pin"
FIELDS = ("version", "repository", "revision")

_SHA = re.compile(r"[0-9a-f]{40}")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


class PinError(ValueError):
    """A pin is malformed, untrusted, or cannot be read; `exit_code` follows the installer's codes."""

    exit_code = 1


class PinUntrusted(PinError):
    """The pinned revision has only `local` provenance and has not passed the ancestry check."""


class PinConflict(PinError):
    """The lock file changed since the change was planned, or is no longer a plain file."""


@dataclasses.dataclass(frozen=True)
class Pin:
    revision: str
    repository: str = APPROVED_REPOSITORY
    version: int = PIN_VERSION

    def __post_init__(self) -> None:
        _validate({"version": self.version, "repository": self.repository, "revision": self.revision},
                  "pin")

    def to_text(self) -> str:
        """The canonical file content: the three fields in order, two-space indented, newline-terminated."""
        return json.dumps({f: getattr(self, f) for f in FIELDS}, indent=2) + "\n"


# ---------------------------------------------------------------- validation


def parse_pin(text: str | bytes, source: str = "pin") -> Pin:
    """Validate pin content, such as a staged blob, naming `source` in any error."""
    if isinstance(text, bytes):
        try:
            text = text.decode("utf-8")
        except UnicodeDecodeError:
            raise PinError(f"{source}: is not UTF-8 text") from None
    try:
        data = json.loads(text, object_pairs_hook=_unique_keys)
    except json.JSONDecodeError as error:
        raise PinError(f"{source}: is not valid JSON: {error}") from None
    except _DuplicateKey as error:
        raise PinError(f"{source}: repeats the field {error}") from None
    _validate(data, source)
    return Pin(data["revision"], data["repository"], data["version"])


def read_pin(path: Path) -> Pin:
    """Read and validate the pin file at `path`, which must be a regular file, not a link."""
    try:
        mode = os.lstat(path).st_mode
        if not stat.S_ISREG(mode):
            raise PinError(f"{path}: is not a regular file")
        payload = path.read_bytes()
    except OSError as error:
        raise PinError(f"{path}: cannot be read: {error.strerror}") from None
    return parse_pin(payload, str(path))


def require_trusted(revision: str, provenance: str | None) -> None:
    """Allow a --lock-file operation to write or accept `revision` only with `upstream` provenance.

    `provenance` is the revision's recorded provenance, None when it is not
    retained. A `local` export needs a passing ancestry check against the
    upstream default branch first; record that, then call this again.
    """
    if provenance == "upstream":
        return
    if provenance == "local":
        raise PinUntrusted(f"revision {revision} is a local export; it must pass the ancestry check "
                           "against the upstream default branch before it can be pinned")
    raise PinUntrusted(f"revision {revision} has no recorded provenance and cannot be pinned")


def _validate(data: object, source: str) -> None:
    if not isinstance(data, dict):
        raise PinError(f"{source}: must be a JSON object")
    missing = [f for f in FIELDS if f not in data]
    extra = sorted(set(data) - set(FIELDS))
    if missing or extra:
        detail = "; ".join(filter(None, [missing and f"missing {', '.join(missing)}",
                                         extra and f"unknown {', '.join(extra)}"]))
        raise PinError(f"{source}: must have exactly version, repository and revision ({detail})")
    version = data["version"]
    if type(version) is not int or version != PIN_VERSION:  # bool and 1.0 are not the integer 1
        raise PinError(f"{source}: version must be the integer {PIN_VERSION}, got {version!r}")
    if data["repository"] != APPROVED_REPOSITORY:
        raise PinError(f"{source}: repository must be {APPROVED_REPOSITORY}, got {data['repository']!r}")
    revision = data["revision"]
    if not isinstance(revision, str) or not _SHA.fullmatch(revision):
        raise PinError(f"{source}: revision must be a full 40-character lowercase hexadecimal commit ID, "
                       f"not a branch, tag or path; got {revision!r}")
    if len(set(revision)) == 1:
        raise PinError(f"{source}: revision {revision} is a placeholder, not a real commit")


class _DuplicateKey(Exception):
    pass


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    seen: dict[str, Any] = {}
    for key, value in pairs:
        if key in seen:
            raise _DuplicateKey(key)
        seen[key] = value
    return seen


# ---------------------------------------------------------------- journaled change


@dataclasses.dataclass(frozen=True)
class PinRecord:
    """A journaled pin change: the lock file's value before and the value the transaction writes.

    `before_text` is None when the file was absent. `transaction` names the
    journal that owns it, and with it the staged file's name; it is set when
    the transaction appends the record.
    """

    path: str
    before_digest: str | None
    before_text: str | None
    after_digest: str
    after_text: str
    transaction: str = ""

    # ------------------------------------------------------------ journal form

    def to_json(self) -> dict[str, Any]:
        return {"type": PIN_RECORD, "path": self.path,
                "before": {"digest": self.before_digest, "text": self.before_text},
                "after": {"digest": self.after_digest, "text": self.after_text}}

    @classmethod
    def from_json(cls, data: dict[str, Any], transaction: str) -> PinRecord:
        """Parse a journal record; raises ValueError when it is malformed."""
        if not isinstance(data, dict) or data.keys() != {"type", "path", "before", "after"}:
            raise ValueError("a pin record must be an object with type, path, before and after")
        path = data["path"]
        if not isinstance(path, str) or not os.path.isabs(path) or os.path.normpath(path) != path:
            raise ValueError(f"pin record path must be absolute and normalized, got {path!r}")
        before_digest, before_text = _value(data["before"], allow_absent=True)
        after_digest, after_text = _value(data["after"], allow_absent=False)
        assert after_digest is not None and after_text is not None
        return cls(path, before_digest, before_text, after_digest, after_text, transaction)

    # ------------------------------------------------------------ mutation

    def recheck(self) -> None:
        """Raise `PinConflict` unless the same path still holds the value observed at planning."""
        path = Path(self.path)
        if not self._same_path():
            raise PinConflict(f"{path}: its directory moved or was redirected since planning")
        if _observe(path) != (self.before_digest, self.before_text is None):
            raise PinConflict(f"{path}: changed since planning")

    def apply(self) -> None:
        """Replace the lock file with the after value; raises `PinConflict` if it changed since planning."""
        path = Path(self.path)
        self.recheck()
        mode = stat.S_IMODE(os.lstat(path).st_mode) if self.before_text is not None else 0o644
        self._replace(self.after_text.encode("utf-8"), mode)

    def undo(self, _paths: object = None) -> bool:
        """Restore the before value. True when restored or already there; False on a conflict."""
        path = Path(self.path)
        self._discard_staged()
        if not self._same_path():
            return False
        digest, absent = _observe(path)
        if (digest, absent) == (self.before_digest, self.before_text is None):
            return True  # never written, or already restored
        if absent or digest != self.after_digest:
            return False  # an edit, removal, branch switch or redirection since the write
        if self.before_text is None:
            os.unlink(path)
            _fsync_directory(path.parent)
        else:
            self._replace(self.before_text.encode("utf-8"), stat.S_IMODE(os.lstat(path).st_mode))
        return True

    def _same_path(self) -> bool:
        parent = os.path.dirname(self.path)
        return os.path.realpath(parent) == parent and os.path.isdir(parent)

    def _staged(self) -> Path:
        path = Path(self.path)
        return path.parent / f".{path.name}.agent-suite-{self.transaction}.tmp"

    def _discard_staged(self) -> None:
        staged = self._staged()
        with contextlib.suppress(FileNotFoundError):
            if stat.S_ISREG(os.lstat(staged).st_mode):
                os.unlink(staged)

    def _replace(self, payload: bytes, mode: int) -> None:
        if not self.transaction:
            raise ValueError("a pin record is applied only as part of a transaction")
        staged = self._staged()
        with contextlib.suppress(FileNotFoundError):
            os.unlink(staged)
        descriptor = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fchmod(handle.fileno(), mode)
                os.fsync(handle.fileno())
            os.replace(staged, self.path)
        except BaseException:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(staged)
            raise
        _fsync_directory(Path(self.path).parent)


def plan_change(path: Path, pin: Pin) -> PinRecord | None:
    """Observe the lock file at `path` and describe replacing it with `pin`; None when it already holds it.

    The path must be absolute; its directory is resolved once here, and the
    change later refuses to act if it resolves elsewhere. An existing lock
    file must be a regular file holding a valid pin, so a transaction never
    overwrites something it cannot restore.
    """
    if not path.is_absolute():
        raise PinError(f"{path}: the lock file path must be absolute")
    parent = os.path.realpath(path.parent)
    if not os.path.isdir(parent):
        raise PinError(f"{path.parent}: is not a directory")
    resolved = os.path.join(parent, path.name)
    after_text = pin.to_text()
    after_digest = digest(after_text.encode("utf-8"))
    if not os.path.lexists(resolved):
        return PinRecord(resolved, None, None, after_digest, after_text)
    read_pin(Path(resolved))  # a regular file holding a valid pin, or PinError
    payload = Path(resolved).read_bytes()
    if digest(payload) == after_digest:
        return None
    return PinRecord(resolved, digest(payload), payload.decode("utf-8"), after_digest, after_text)


def digest(payload: bytes) -> str:
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def _observe(path: Path) -> tuple[str | None, bool]:
    """(digest, absent) for a regular file or a missing path; ("other", False) for anything else."""
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        return None, True
    if not stat.S_ISREG(mode):
        return "other", False
    return digest(path.read_bytes()), False


def _value(value: object, *, allow_absent: bool) -> tuple[str | None, str | None]:
    if not isinstance(value, dict) or value.keys() != {"digest", "text"}:
        raise ValueError("a pin value must be an object with digest and text")
    found, text = value["digest"], value["text"]
    if found is None and text is None and allow_absent:
        return None, None
    if not isinstance(text, str) or not isinstance(found, str) or not _DIGEST.fullmatch(found):
        raise ValueError("a pin value carries its text and a sha256 digest")
    if digest(text.encode("utf-8")) != found:
        raise ValueError("a pin value's digest does not match its text")
    return found, text


def _fsync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


# ---------------------------------------------------------------- offline check


def main(argv: list[str]) -> int:
    """`validate FILE` or `validate -` (stdin): exit 0 for a valid pin, 1 for an invalid one, 2 on usage."""
    if len(argv) != 2 or argv[0] != "validate":
        print("usage: install_lock.py validate FILE|-", file=sys.stderr)
        return 2
    try:
        if argv[1] == "-":
            parse_pin(sys.stdin.buffer.read(), "stdin")
        else:
            read_pin(Path(argv[1]))
    except PinError as error:
        print(f"agent-suite.lock: {error}", file=sys.stderr)
        return error.exit_code
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
