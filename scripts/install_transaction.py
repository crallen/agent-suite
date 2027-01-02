"""Apply a reconciliation plan under a journal, verify it, commit it, and recover interrupted ones.

    writer = install_transaction.Writer(revision=sha, tree_digest="sha256:...")
    with install_transaction.session(paths, writer) as tx:  # locks, then recovers first
        plan = install_plan.plan(paths, tx.manifest, request)
        if plan.blocked:
            ...report plan.conflicts and stop...
        tx.apply(plan)

A session holds the operation lock for its whole life and finishes any
unfinished transaction before yielding, so a plan is always computed against
recovered state. `apply` rechecks each action's observed state and the
destination's ancestors at mutation time, records the path's before and
intended after state in the journal before touching it, stages link
replacements beside the destination and renames them into place, verifies
every managed destination, then commits the manifest under the journal.

The manifest write is the commit point. A failure before it restores every
journaled path, in reverse, and raises `TransactionAborted` (exit 3). After
an interruption, the next session does the same, or, when the journal is
committing and the manifest already holds the new state, only discards the
journal. Restoration touches a path only while it still holds the state the
transaction wrote; anything else is preserved with the journal and reported
by `RecoveryError` (exit 4). Restoring is idempotent, so an interrupted
recovery is simply run again.

The journal is a list of typed records: destination paths (`"path"`) and a
pin change (`"pin"`, `install_lock.PinRecord`), which `apply` writes after
verification and before the commit point, so a failed pin write rolls back
the activation. A Claude settings migration (`install_settings.Migration`) adds
two more: `"settings"`, the local file written in place of the destination's
prior state, absent or a link to the legacy package file, and
`"settings-retire"`, the package copy's removal, undone from the private
backup under `backups/<transaction>/settings.json`. The local file is written
after the destinations, verified with them, and the package copy retired
just before the commit point, once the backup and the local file verify and
the package is rechecked. If either file changed after the local write,
both are preserved with the journal (`RecoveryError`, exit 4). An installer
that meets a type it does not know stops with exit 4 rather than guessing.

Standard library only, Python 3.12+.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime
import errno
import json
import os
import re
import stat
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import install_lock
import install_plan as ip
import install_settings
from install_state import (
    DIRECTORY,
    HARNESSES,
    DIRECTORY_LINK,
    FILE_LINK,
    Activation,
    Manifest,
    Paths,
    StateError,
    UnsafePathError,
    VersionRecord,
    atomic_write_json,
    empty_manifest,
    manifest_from_json,
    make_directories,
    manifest_to_json,
    operation_lock,
    read_manifest,
    state_schema,
    write_manifest,
)

JOURNAL_VERSION = 1
APPLYING = "applying"
COMMITTING = "committing"
PATH_RECORD = "path"

_SHA = re.compile(r"[0-9a-f]{40}")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
# The only files a settings migration writes and retires, relative to HOME and the dotfiles root.
CLAUDE_SETTINGS = ".claude/settings.json"
PACKAGE_SETTINGS = "claude/.claude/settings.json"

# A settings or other check run after the destinations verify; it returns
# one message per problem, and any message fails the transaction.
Verifier = Callable[[], Iterable[str]]


def _checkpoint(stage: str) -> None:
    """A no-op between mutation stages; tests replace it to simulate a crash there."""


class TransactionError(Exception):
    exit_code = 1


class TransactionAborted(TransactionError):
    """The transaction failed and every path it touched was restored."""

    exit_code = 3


class RecoveryError(TransactionError):
    """Recovery cannot safely finish; the journal is preserved for manual intervention."""

    exit_code = 4

    def __init__(self, message: str, journal: Path, affected: Sequence[str] = ()) -> None:
        self.journal = journal
        self.affected = tuple(affected)
        detail = "".join(f"\n  {path}" for path in self.affected)
        super().__init__(f"{message}; the journal is preserved at {journal}{detail}")


@dataclasses.dataclass(frozen=True)
class Writer:
    """The installer revision writing a journal and a digest of its exported tree."""

    revision: str
    tree_digest: str

    def __post_init__(self) -> None:
        if not _SHA.fullmatch(self.revision):
            raise ValueError(f"writer revision must be a full 40-character commit ID, got {self.revision!r}")
        if not _DIGEST.fullmatch(self.tree_digest):
            raise ValueError(f"writer tree digest must be sha256:<64 hex>, got {self.tree_digest!r}")

    def to_json(self) -> dict[str, str]:
        return {"revision": self.revision, "tree_digest": self.tree_digest}


@dataclasses.dataclass(frozen=True)
class PendingRecovery:
    """An unfinished transaction, as read-only diagnostics report it."""

    journal: Path
    writer: Writer | None
    phase: str | None
    affected: tuple[str, ...]
    error: str | None = None  # set when the journal cannot be read


# ---------------------------------------------------------------- public entry points


@contextlib.contextmanager
def session(paths: Paths, writer: Writer, *, lock_file: Path | None = None) -> Iterator[Session]:
    """Hold the operation lock, recover any unfinished transaction, then yield.

    `lock_file` is the pin file the command was given, the only one whose
    journaled change recovery restores. Raises
    `install_state.LockHeldError` when another operation runs, and
    `RecoveryError` when a pending transaction cannot be recovered here.
    """
    with operation_lock(paths):
        _recover_pending(paths, writer, lock_file)
        _migrate_state(paths)
        yield Session(paths, writer, read_manifest(paths) or empty_manifest())


def recover(paths: Paths, writer: Writer, *, lock_file: Path | None = None) -> str | None:
    """Recover an unfinished transaction under the lock: "committed", "restored" or None."""
    with operation_lock(paths):
        return _recover_pending(paths, writer, lock_file)


def _migrate_state(paths: Paths) -> None:
    """Rewrite a schema 1 manifest as schema 2, recording each retained version's tree digest.

    Runs under the lock after recovery, since a pending journal compares
    the manifest byte for byte. A version directory still present gets the
    digest of what is on disk now, which the first installer sealed; a
    missing one is forgotten, as `prune` would, unless it is `current`.
    The write is atomic: an interruption leaves schema 1 for the next
    session to migrate again.
    """
    if state_schema(paths) != 1:
        return
    import install_bootstrap as ib  # deferred: the bootstrap builds on this module

    manifest = read_manifest(paths)
    assert manifest is not None
    versions = {}
    for sha, record in manifest.versions.items():
        digest = record.digest
        if digest is None:
            root = paths.version(sha)
            if root.is_symlink() or not root.is_dir():
                if sha == manifest.current:
                    raise StateError(f"{paths.manifest}: the current version {sha} is missing from {root}, "
                                     "so its state cannot be migrated; reinstall from a checkout")
                continue
            digest = ib.tree_digest(root)
        versions[sha] = VersionRecord(record.provenance, digest)
    _checkpoint("state:migrate")
    write_manifest(paths, dataclasses.replace(manifest, versions=versions))


def pending_recovery(paths: Paths) -> PendingRecovery | None:
    """Describe an unfinished transaction without locking or changing anything."""
    if not os.path.lexists(paths.journal):
        return None
    try:
        journal = _Journal.read(paths)
    except RecoveryError as error:
        return PendingRecovery(paths.journal, None, None, (), str(error))
    return PendingRecovery(paths.journal, journal.writer, journal.phase,
                           tuple(r.path for r in journal.records))


def next_manifest(manifest: Manifest, plan: ip.Plan, *, activated_at: str,
                  new_versions: Mapping[str, VersionRecord] | None = None) -> Manifest:
    """The manifest after `plan` commits.

    Entries and harness records of unplanned harnesses carry over; planned
    harnesses take every action's record. A change of `current` appends to
    the history, and its revision must be retained in `versions`.
    """
    planned = set(plan.harnesses)
    entries = [e for e in manifest.entries if e.harness not in planned]
    entries += [a.record for a in plan.actions if a.record is not None]
    harnesses = {h: r for h, r in manifest.harnesses.items() if h not in planned}
    harnesses.update({h: r for h, r in plan.harness_records.items() if r is not None})
    versions = {**manifest.versions, **(new_versions or {})}
    if plan.current_after is not None and plan.current_after not in versions:
        raise ValueError(f"current revision {plan.current_after} is not a retained version")
    history = manifest.history
    if plan.changes_current and plan.current_after is not None:
        history = (*history, Activation(plan.current_after, activated_at))
    return Manifest(tuple(entries), versions, harnesses, plan.current_after, history, manifest.promotion)


class Session:
    """The locked, recovered state one mutating invocation works against."""

    def __init__(self, paths: Paths, writer: Writer, manifest: Manifest) -> None:
        self.paths = paths
        self.writer = writer
        self.manifest = manifest
        self.transaction: str | None = None  # the last transaction `apply` journaled

    def apply(self, plan: ip.Plan, *, new_versions: Mapping[str, VersionRecord] | None = None,
              verifiers: Sequence[Verifier] = (), now: datetime.datetime | None = None,
              pin: install_lock.PinRecord | None = None,
              settings: install_settings.Migration | None = None) -> Manifest:
        """Apply, verify and commit `plan`, and replace the lock file when `pin` is given.

        `pin` comes from `install_lock.plan_change`; it is written only after
        verification passes and restored with everything else on failure.
        `settings` migrates legacy Claude settings into a local file in the
        same transaction; the backup it leaves is never removed.

        Raises ValueError for a blocked plan before anything is written,
        `TransactionAborted` when it failed and was restored, and
        `RecoveryError` when it failed and could not be restored.
        """
        if plan.blocked:
            raise ValueError("a blocked plan cannot be applied")
        activated_at = (now or datetime.datetime.now(datetime.UTC)).isoformat(timespec="seconds")
        after = next_manifest(self.manifest, plan, activated_at=activated_at, new_versions=new_versions)
        after = manifest_from_json(manifest_to_json(after), self.paths.manifest)  # canonical order
        steps = self._steps(plan)
        before_json = _manifest_json(self.paths)
        if not steps and pin is None and settings is None and before_json == manifest_to_json(after):
            problems = self._verify(plan, verifiers)  # nothing to change, but never report drift as success
            if problems:
                raise TransactionAborted(f"nothing was changed: {_VerificationFailed(problems)}")
            return self.manifest

        journal = _Journal(self.paths, uuid.uuid4().hex, self.writer, APPLYING,
                           before_json, manifest_to_json(after), [])
        self.transaction = journal.transaction
        journal.write()
        try:
            for index, step in enumerate(steps):
                self._mutate(journal, index, step)
            if settings is not None:
                self._write_settings(journal, settings)
            _fsync_parents(step.path for step in steps)
            problems = self._verify(plan, verifiers)
            if settings is not None and (problem := settings.live_problem()):
                problems.append(problem)
            if problems:
                raise _VerificationFailed(problems)
            if settings is not None:
                self._retire_settings(journal, settings)
            if pin is not None:
                self._replace_pin(journal, pin)
            journal.phase = COMMITTING
            journal.write()
            _checkpoint("commit:before-manifest")
            write_manifest(self.paths, after)
            _checkpoint("commit:after-manifest")
        except _SettingsChanged as error:
            # Someone edited one of the files since the local write: keep both and the journal.
            raise RecoveryError(f"{error}; both settings files are preserved", self.paths.journal,
                                [str(settings.destination), str(settings.package)]) from None
        except Exception as error:
            if _recover_journal(journal, Path(pin.path) if pin is not None else None) == "committed":
                self.manifest = after
                return after
            raise TransactionAborted(f"transaction failed and was restored: {error}") from error
        try:
            journal.remove()
        except OSError as error:
            raise RecoveryError(f"the transaction committed, but its journal cannot be removed ({error.strerror}); "
                                "the next repair or install removes it", self.paths.journal) from None
        _checkpoint("commit:after-journal")
        self.manifest = after
        return after

    def record(self, manifest: Manifest) -> Manifest:
        """Commit a manifest change that touches no destination, such as forgetting pruned versions.

        One atomic write under the lock needs no journal; entries, harnesses,
        `current` and history must be unchanged, since those only move
        through `apply`.
        """
        kept = ("entries", "harnesses", "current", "history")
        before, after = manifest_to_json(self.manifest), manifest_to_json(manifest)
        changed = [key for key in kept if before[key] != after[key]]
        if changed:
            raise ValueError(f"record cannot change {', '.join(changed)}; apply a plan instead")
        if after != before:
            write_manifest(self.paths, manifest)
            self.manifest = manifest_from_json(after, self.paths.manifest)
        return self.manifest

    # ------------------------------------------------------------ steps

    def _steps(self, plan: ip.Plan) -> list[_Step]:
        steps = []
        if plan.current_after is not None:
            # Switched when the plan changes it, and repaired when it drifted.
            current = self.paths.current
            wanted = {"kind": "link", "link_text": str(self.paths.version(plan.current_after))}
            if _state(current) != wanted:
                steps.append(_Step("current", current, _state(current), wanted))
        for action in plan.changes:
            after = _INTENDED.get(action.kind)
            if after is None:
                continue  # release: only the manifest changes
            steps.append(_Step(action.kind, action.path, action.observed.to_json(),
                               after(action), self._backup_of(action)))
        return steps

    def _backup_of(self, action: ip.Action) -> bool:
        return action.kind == ip.ADOPT and action.observed.kind in ("file", "directory")

    def _mutate(self, journal: _Journal, index: int, step: _Step) -> None:
        path = step.path
        if step.kind in ("current", ip.SET_ACTIVATION):
            _make_directories(self.paths, path.parent)  # installer storage
        if not _safe_ancestors(self.paths, path):
            raise _Mismatch(f"{path}: an ancestor is no longer a real directory")
        if _state(path) != step.observed:
            raise _Mismatch(f"{path}: changed since planning")

        before = dict(step.observed)
        if step.backup:
            before["backup"] = str(self.paths.backups / journal.transaction / f"{index:04d}-{path.name}")
        journal.records.append(_PathRecord(str(path), before, step.after, journal.transaction))
        journal.write()
        _checkpoint(f"apply:{index}:before")

        if step.backup:
            backup = Path(before["backup"])
            _make_directories(self.paths, backup.parent)
            os.rename(path, backup)
            _checkpoint(f"apply:{index}:moved-aside")
        if step.kind == ip.ADOPT_DIRECTORY:
            # Only the legacy link goes; whatever it reached is never touched.
            os.unlink(path)
            _checkpoint(f"apply:{index}:unlinked")
        _reach(path, step.after, journal.transaction)
        _checkpoint(f"apply:{index}:after")

    def _write_settings(self, journal: _Journal, migration: install_settings.Migration) -> None:
        """Back the package settings up privately, then write them as the local file."""
        live = migration.destination
        if not _safe_ancestors(self.paths, live):
            raise _Mismatch(f"{live}: an ancestor is no longer a real directory")
        if _state(live) != migration.prior_state:
            raise _Mismatch(f"{live}: changed since planning")
        try:
            payload = migration.read_package()
        except install_settings.SettingsError as error:
            raise _Mismatch(str(error)) from None
        install_settings.write_backup(migration.backup(self.paths.backups, journal.transaction), payload)

        record = install_settings.LiveRecord(str(live), migration.prior_state, migration.digest,
                                             journal.transaction)
        journal.records.append(record)
        journal.write()
        _checkpoint("settings:before")
        install_settings.write_live(record, payload)
        _checkpoint("settings:after")

    def _retire_settings(self, journal: _Journal, migration: install_settings.Migration) -> None:
        """Remove the package copy once the backup and the local file verify and the package is unchanged."""
        changed = migration.live_problem() or migration.package_problem()
        if changed:
            raise _SettingsChanged(changed)
        backup = migration.backup(self.paths.backups, journal.transaction)
        problem = install_settings.backup_problem(backup, migration.digest)
        if problem:
            raise _Mismatch(problem)
        record = install_settings.RetireRecord(str(migration.package), str(backup), migration.digest,
                                               migration.mode, journal.transaction)
        journal.records.append(record)
        journal.write()
        _checkpoint("settings:retire:before")
        record.retire()
        _checkpoint("settings:retire:after")

    def _replace_pin(self, journal: _Journal, pin: install_lock.PinRecord) -> None:
        record = dataclasses.replace(pin, transaction=journal.transaction)
        try:
            record.recheck()  # before journaling, so a foreign value is never mistaken for ours
        except install_lock.PinConflict as error:
            raise _Mismatch(str(error)) from None
        journal.records.append(record)
        journal.write()
        _checkpoint("pin:before")
        record.apply()
        _checkpoint("pin:after")

    # ------------------------------------------------------------ verification

    def _verify(self, plan: ip.Plan, verifiers: Sequence[Verifier]) -> list[str]:
        problems = []
        if plan.current_after is not None:
            expected = str(self.paths.version(plan.current_after))
            if _link_text(self.paths.current) != expected:
                problems.append(f"{self.paths.current}: does not link to {expected}")
        for action in plan.actions:
            path = action.path
            if action.kind == ip.SET_ACTIVATION or (action.kind == ip.KEEP and action.entry_type is None):
                if _link_text(path) != action.link_target:
                    problems.append(f"{path}: activation does not link to {action.link_target}")
            elif action.kind in (ip.REMOVE_LINK, ip.REMOVE_ACTIVATION) and os.path.lexists(path):
                problems.append(f"{path}: still present after removal")
            if action.record is not None:
                problems.extend(_verify_entry(path, action.record))
        for verifier in verifiers:
            problems.extend(verifier())
        return problems


# ---------------------------------------------------------------- recovery


def _recover_pending(paths: Paths, writer: Writer, lock_file: Path | None = None) -> str | None:
    if not os.path.lexists(paths.journal):
        return None
    journal = _Journal.read(paths)
    if journal.writer != writer:
        raise RecoveryError(
            f"the unfinished transaction was written by installer {journal.writer.revision} "
            f"({journal.writer.tree_digest}), which must recover it", paths.journal,
            [r.path for r in journal.records])
    return _recover_journal(journal, lock_file)


def _recover_journal(journal: _Journal, lock_file: Path | None = None) -> str:
    """Finish `journal`: keep a committed transaction, otherwise restore every path."""
    paths = journal.paths
    recorded = _manifest_json(paths)
    if journal.phase == COMMITTING and recorded == journal.manifest_after:
        _remove_journal(journal)
        return "committed"
    if recorded != journal.manifest_before:
        raise RecoveryError("the manifest changed since the transaction began", paths.journal,
                            [str(paths.manifest)])
    _check_pins(journal, lock_file)
    conflicts = []
    for index, record in reversed(list(enumerate(journal.records))):
        _checkpoint(f"recover:{index}:before")
        try:
            restored = record.undo(paths)
        except OSError as error:
            restored, conflicts = False, [*conflicts, f"{record.path}: {error.strerror}"]
            continue
        except ValueError as error:  # a state the transaction can never produce
            restored, conflicts = False, [*conflicts, f"{record.path}: {error}"]
            continue
        if not restored:
            conflicts.append(record.path)
        _checkpoint(f"recover:{index}:after")
    if conflicts:
        raise RecoveryError("recovery cannot safely restore these paths", paths.journal, conflicts)
    _remove_journal(journal)
    _checkpoint("recover:after-journal")
    return "restored"


def _remove_journal(journal: _Journal) -> None:
    try:
        journal.remove()
    except OSError as error:
        raise RecoveryError(f"recovery finished, but the journal cannot be removed ({error.strerror})",
                            journal.paths.journal) from None


# ---------------------------------------------------------------- journal


@dataclasses.dataclass
class _PathRecord:
    """A destination's state before the transaction and the state it intended."""

    path: str
    before: dict[str, Any]  # kind, link_text, and backup when the entry was moved aside
    after: dict[str, Any]
    transaction: str

    def to_json(self) -> dict[str, Any]:
        return {"type": PATH_RECORD, "path": self.path, "before": self.before, "after": self.after}

    @classmethod
    def from_json(cls, data: dict[str, Any], transaction: str) -> _PathRecord:
        _fields(data, {"type", "path", "before", "after"}, "record")
        path = data["path"]
        if not isinstance(path, str) or not os.path.isabs(path):
            raise _Malformed(f"record path must be absolute, got {path!r}")
        return cls(path, _path_state(data["before"], backup=True), _path_state(data["after"]), transaction)

    def undo(self, paths: Paths) -> bool:
        """Restore the before state. True when restored or already there; False on a conflict."""
        path = Path(self.path)
        _discard_staged(path, self.transaction)
        if not _safe_ancestors(paths, path):
            return False
        now = _state(path)
        backup = Path(self.before["backup"]) if self.before.get("backup") else None
        before = {"kind": self.before["kind"], "link_text": self.before["link_text"]}
        if now == before and (backup is None or not os.path.lexists(backup)):
            return True
        if backup is not None:
            # Moved aside: restore only while the destination is absent or the link we wrote.
            if now not in (self.after, _ABSENT) or not os.path.lexists(backup):
                return False
            if now != _ABSENT:
                os.unlink(path)
            os.rename(backup, path)
            return True
        if before["kind"] == "link" and self.after["kind"] == "directory":
            # An adopted directory link: remove the directory while it is still
            # empty, then restore the link, also when interrupted between the two.
            if now == self.after:
                try:
                    os.rmdir(path)
                except OSError as error:
                    if error.errno in (errno.ENOTEMPTY, errno.EEXIST):
                        return False  # content appeared inside the adopted directory
                    raise
            elif now != _ABSENT:
                return False
            _reach(path, before, self.transaction)
            return True
        if now != self.after:
            return False
        if before["kind"] == "missing" and now["kind"] == "directory":
            try:
                os.rmdir(path)
            except OSError as error:
                if error.errno in (errno.ENOTEMPTY, errno.EEXIST):
                    return False  # content appeared inside a directory the suite created
                raise
        elif before["kind"] == "missing":
            os.unlink(path)
        else:
            _reach(path, before, self.transaction)
        return True


_RECORD_TYPES: dict[str, Callable[[dict[str, Any], str], Any]] = {
    PATH_RECORD: _PathRecord.from_json,
    install_lock.PIN_RECORD: install_lock.PinRecord.from_json,
    install_settings.LIVE_RECORD: install_settings.LiveRecord.from_json,
    install_settings.RETIRE_RECORD: install_settings.RetireRecord.from_json,
}


@dataclasses.dataclass
class _Journal:
    paths: Paths
    transaction: str
    writer: Writer
    phase: str
    manifest_before: dict[str, Any] | None
    manifest_after: dict[str, Any]
    records: list[Any]  # _PathRecord, install_lock.PinRecord or install_settings records

    def write(self) -> None:
        atomic_write_json(self.paths.journal, {
            "journal_version": JOURNAL_VERSION,
            "transaction": self.transaction,
            "writer": self.writer.to_json(),
            "phase": self.phase,
            "manifest_before": self.manifest_before,
            "manifest_after": self.manifest_after,
            "records": [r.to_json() for r in self.records],
        })

    def remove(self) -> None:
        os.unlink(self.paths.journal)
        _fsync_parents([self.paths.journal])

    @classmethod
    def read(cls, paths: Paths) -> _Journal:
        try:
            data = json.loads(paths.journal.read_bytes())
            if not isinstance(data, dict):
                raise _Malformed("the journal must be a JSON object")
            if data.get("journal_version") != JOURNAL_VERSION:
                raise _Malformed(f"journal version {data.get('journal_version')!r} is not supported")
            _fields(data, {"journal_version", "transaction", "writer", "phase",
                           "manifest_before", "manifest_after", "records"}, "journal")
            writer = data["writer"]
            _fields(writer, {"revision", "tree_digest"}, "writer")
            transaction = data["transaction"]
            if not isinstance(transaction, str) or not re.fullmatch(r"[0-9a-f]{32}", transaction):
                raise _Malformed(f"transaction id {transaction!r} is malformed")
            if data["phase"] not in (APPLYING, COMMITTING):
                raise _Malformed(f"phase {data['phase']!r} is unknown")
            for key in ("manifest_before", "manifest_after"):
                if data[key] is not None or key == "manifest_after":
                    manifest_from_json(data[key], paths.journal)
            if not isinstance(data["records"], list):
                raise _Malformed("records must be a list")
            records = []
            for record in data["records"]:
                kind = record.get("type") if isinstance(record, dict) else None
                if kind not in _RECORD_TYPES:
                    raise _Malformed(f"record type {kind!r} is unknown to this installer")
                records.append(_RECORD_TYPES[kind](record, transaction))
            _check_records(paths, transaction, records, data["manifest_before"], data["manifest_after"])
            return cls(paths, transaction, Writer(writer["revision"], writer["tree_digest"]),
                       data["phase"], data["manifest_before"], data["manifest_after"], records)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, _Malformed, StateError, ValueError) as error:
            raise RecoveryError(f"the transaction journal cannot be read: {error}", paths.journal) from None


class _Malformed(Exception):
    pass


def _fields(value: object, expected: set[str], where: str) -> None:
    if not isinstance(value, dict) or value.keys() != expected:
        raise _Malformed(f"{where} must be an object with {', '.join(sorted(expected))}")


def _check_records(paths: Paths, transaction: str, records: Sequence[Any],
                   before: dict[str, Any] | None, after: dict[str, Any]) -> None:
    """Accept only records a transaction could have written, so a tampered journal cannot steer recovery.

    A record names `current`, an activation link, or a destination either
    manifest owns; its intended state is one `apply` produces; a moved-aside
    entry's backup is this transaction's own, numbered by the record.
    """
    managed = {str(paths.current), *(str(paths.active_link(h)) for h in HARNESSES)}
    directories = set()
    for data in (before, after):
        if data is not None:
            entries = manifest_from_json(data, paths.journal).entries
            managed.update(e.destination for e in entries)
            directories.update(e.destination for e in entries if e.entry_type == "directory")
    for index, record in enumerate(records):
        if isinstance(record, install_settings.LiveRecord):
            expected = str(paths.home / CLAUDE_SETTINGS)
            if record.path != expected:
                raise _Malformed(f"record {index} writes settings at {record.path}, not {expected}")
            continue
        if isinstance(record, install_settings.RetireRecord):
            _check_retire(paths, transaction, index, record, records[:index])
            continue
        if not isinstance(record, _PathRecord):
            continue  # a pin record is bound to the --lock-file at recovery (_check_pins)
        if record.path not in managed:
            raise _Malformed(f"record {index} names {record.path}, which the transaction does not manage")
        if record.after["kind"] not in ("link", "directory", "missing"):
            raise _Malformed(f"record {index} intends a {record.after['kind']}, which no transaction produces")
        if record.after["kind"] == "directory" and record.path not in directories:
            raise _Malformed(f"record {index} makes {record.path} a directory, which neither manifest records")
        backup = record.before.get("backup")
        expected = str(paths.backups / transaction / f"{index:04d}-{Path(record.path).name}")
        if backup is not None and backup != expected:
            raise _Malformed(f"record {index} keeps its backup at {backup}, not {expected}")
        if record.before["kind"] == "file" and backup is None:
            raise _Malformed(f"record {index} replaced a file without moving it aside")


def _check_retire(paths: Paths, transaction: str, index: int, record: install_settings.RetireRecord,
                  earlier: Sequence[Any]) -> None:
    """A package retirement follows the local write and only ever restores a dotfiles Claude package copy."""
    if not any(isinstance(r, install_settings.LiveRecord) for r in earlier):
        raise _Malformed(f"record {index} retires a package copy no settings write preceded")
    if not record.path.endswith(f"/{PACKAGE_SETTINGS}") or not Path(record.path).is_relative_to(paths.home):
        raise _Malformed(f"record {index} retires {record.path}, which is not a dotfiles {PACKAGE_SETTINGS} "
                         "under the home directory")
    expected = str(paths.backups / transaction / "settings.json")
    if record.backup != expected:
        raise _Malformed(f"record {index} keeps its backup at {record.backup}, not {expected}")
    if record.mode & ~0o777:
        raise _Malformed(f"record {index} restores mode {record.mode:o}, which a package copy never has")


def _check_pins(journal: _Journal, lock_file: Path | None) -> None:
    """Refuse to restore a pin file other than the one this command was given with --lock-file.

    The journal cannot prove where the pin it changed lives, so the owner
    names it again; a mismatch keeps the journal (exit 4).
    """
    for index, record in enumerate(journal.records):
        if isinstance(record, install_lock.PinRecord) and (lock_file is None or record.path != str(lock_file)):
            given = f"; --lock-file names {lock_file}" if lock_file is not None else ""
            raise RecoveryError(
                f"the unfinished transaction changed the pin file {record.path} (record {index}){given}; "
                f"recover it with `agent-suite recover --lock-file {record.path}` if that is your pin file",
                journal.paths.journal, [record.path])


def _path_state(value: object, backup: bool = False) -> dict[str, Any]:
    keys = {"kind", "link_text"}
    if backup and isinstance(value, dict) and "backup" in value:
        keys.add("backup")
    _fields(value, keys, "path state")
    assert isinstance(value, dict)
    if value["kind"] not in ("missing", "link", "directory", "file"):
        raise _Malformed(f"path state kind {value['kind']!r} is unknown")
    if (value["kind"] == "link") != isinstance(value["link_text"], str):
        raise _Malformed("only a link state carries link text")
    if "backup" in value and (value["kind"] not in ("file", "directory")
                              or not isinstance(value["backup"], str) or not os.path.isabs(value["backup"])):
        raise _Malformed("a backup is an absolute path recorded for a moved-aside file or directory")
    return dict(value)


# ---------------------------------------------------------------- filesystem


@dataclasses.dataclass(frozen=True)
class _Step:
    kind: str
    path: Path
    observed: dict[str, Any]
    after: dict[str, Any]
    backup: bool = False


class _Mismatch(Exception):
    pass


class _SettingsChanged(Exception):
    """A migrated settings file or its package copy changed after the local write."""


class _VerificationFailed(Exception):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("verification failed: " + "; ".join(problems))


_ABSENT = {"kind": "missing", "link_text": None}

_INTENDED: dict[str, Callable[[ip.Action], dict[str, Any]]] = {
    ip.CREATE_DIRECTORY: lambda a: {"kind": "directory", "link_text": None},
    ip.ADOPT_DIRECTORY: lambda a: {"kind": "directory", "link_text": None},
    ip.REMOVE_DIRECTORY: lambda a: _ABSENT,
    ip.REMOVE_LINK: lambda a: _ABSENT,
    ip.REMOVE_ACTIVATION: lambda a: _ABSENT,
    **{kind: (lambda a: {"kind": "link", "link_text": a.link_target})
       for kind in (ip.SET_ACTIVATION, ip.CREATE_LINK, ip.REPLACE_LINK, ip.REPAIR_LINK, ip.ADOPT)},
}


def _state(path: Path) -> dict[str, Any]:
    """The journal's view of a path: its kind, and its text when it is a link."""
    try:
        mode = os.lstat(path).st_mode
    except (FileNotFoundError, NotADirectoryError):
        return dict(_ABSENT)
    if stat.S_ISLNK(mode):
        return {"kind": "link", "link_text": os.readlink(path)}
    if stat.S_ISDIR(mode):
        return {"kind": "directory", "link_text": None}
    return {"kind": "file" if stat.S_ISREG(mode) else "other", "link_text": None}


def _reach(path: Path, state: dict[str, Any], transaction: str) -> None:
    """Change `path` to `state`: link it atomically, create it, or remove it."""
    if state["kind"] == "link":
        staged = _staged(path, transaction)
        with contextlib.suppress(FileNotFoundError):
            os.unlink(staged)
        os.symlink(state["link_text"], staged)
        os.replace(staged, path)
    elif state["kind"] == "directory":
        os.mkdir(path)
    elif state["kind"] == "missing":
        if _state(path)["kind"] == "directory":
            try:
                os.rmdir(path)
            except OSError as error:
                if error.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                    raise  # a non-empty suite directory is kept; the plan says so
        else:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(path)
    else:
        raise ValueError(f"cannot produce a {state['kind']} at {path}")


def _staged(path: Path, transaction: str) -> Path:
    return path.parent / f".{path.name}.agent-suite-{transaction}.tmp"


def _discard_staged(path: Path, transaction: str) -> None:
    staged = _staged(path, transaction)
    if os.path.islink(staged):
        os.unlink(staged)


def _make_directories(paths: Paths, directory: Path) -> None:
    try:
        make_directories(paths, directory)
    except UnsafePathError as error:
        raise _Mismatch(str(error)) from None


def _safe_ancestors(paths: Paths, path: Path) -> bool:
    """Whether every component between its canonical root and `path` is a real directory."""
    roots = sorted((paths.home, paths.data_home), key=lambda r: len(r.parts), reverse=True)
    root = next((r for r in roots if path != r and path.is_relative_to(r)), None)
    if root is None or os.path.normpath(path) != str(path):
        return False
    directory = root
    for part in path.relative_to(root).parts[:-1]:
        directory = directory / part
        try:
            mode = os.lstat(directory).st_mode
        except OSError:
            return False
        if not stat.S_ISDIR(mode):
            return False
    return True


def _verify_entry(path: Path, record: Any) -> list[str]:
    if record.entry_type == DIRECTORY:
        if _state(path)["kind"] != "directory":
            return [f"{path}: is not a real directory"]
        return []
    if _link_text(path) != record.link_target:
        return [f"{path}: does not link to {record.link_target}"]
    resolved = os.path.realpath(path)
    if resolved != os.path.realpath(record.resolved_target):
        return [f"{path}: resolves to {resolved}, expected {record.resolved_target}"]
    try:
        mode = os.stat(path).st_mode
    except OSError:
        return [f"{path}: dangles"]
    expected = {FILE_LINK: stat.S_ISREG, DIRECTORY_LINK: stat.S_ISDIR}[record.entry_type]
    if not expected(mode):
        return [f"{path}: does not resolve to a {record.entry_type.removesuffix('-link')}"]
    return []


def _link_text(path: Path) -> str | None:
    try:
        return os.readlink(path)
    except OSError:
        return None


def _manifest_json(paths: Paths) -> dict[str, Any] | None:
    try:
        return json.loads(paths.manifest.read_bytes())
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise RecoveryError(f"the manifest cannot be read: {error}", paths.journal, [str(paths.manifest)]) from None


def _fsync_parents(paths: Iterable[Path]) -> None:
    for directory in sorted({p.parent for p in paths}):
        with contextlib.suppress(FileNotFoundError):
            descriptor = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)

