#!/usr/bin/env python3
"""Tests for install_transaction.py: applying, verifying, committing and recovering plans.

    python3 scripts/test_install_transaction.py

Interruptions are simulated by raising `Crash`, a BaseException the
transaction does not catch, at a named stage, so nothing after the stage runs,
as when the process dies; the operation lock drops with its file descriptor.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import install_lock  # noqa: E402
import install_plan as ip  # noqa: E402
import install_state  # noqa: E402
import install_transaction as it  # noqa: E402
from install_state import Activation, HarnessRecord, VersionRecord  # noqa: E402
from test_install_harnesses import make_suite  # noqa: E402

DIGEST = "sha256:" + "0" * 64

SHA_A = "a" * 40
SHA_B = "b" * 40
WRITER = it.Writer(revision="c" * 40, tree_digest="sha256:" + "d" * 64)
OTHER_WRITER = it.Writer(revision="e" * 40, tree_digest="sha256:" + "f" * 64)
NOW = datetime.datetime(2027, 1, 1, tzinfo=datetime.UTC)


class Crash(BaseException):
    pass


def tree(root: Path) -> dict[str, tuple]:
    """Every path under `root` with its type and link text or bytes, never following links."""
    found = {}
    for directory, names, files in os.walk(root):
        for name in names + files:
            path = Path(directory) / name
            mode = os.lstat(path).st_mode
            if stat.S_ISLNK(mode):
                found[str(path)] = ("link", os.readlink(path))
            elif stat.S_ISDIR(mode):
                found[str(path)] = ("dir",)
            else:
                found[str(path)] = ("file", path.read_bytes())
    return found


class Sandbox(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(os.path.realpath(scratch.name))
        self.home = self.root / "home"
        self.home.mkdir()
        self.paths = install_state.resolve_paths({"HOME": str(self.home)})
        make_suite(self.paths.version(SHA_A))
        make_suite(self.paths.version(SHA_B), skills=("beta", "gamma"), codex=("beta",),
                   antigravity=("beta",), agents=("security-analyst",))

    # ------------------------------------------------------------ helpers

    def plan(self, manifest, *install, uninstall=(), revision=None, recognizers=()) -> ip.Plan:
        result = ip.plan(self.paths, manifest, ip.Request(install, tuple(uninstall), revision), recognizers)
        self.assertFalse(result.blocked, result.conflicts)
        return result

    def run_tx(self, *install, uninstall=(), revision=None, recognizers=(), verifiers=(), before_apply=None):
        with it.session(self.paths, WRITER) as tx:
            plan = self.plan(tx.manifest, *install, uninstall=uninstall, revision=revision,
                             recognizers=recognizers)
            if before_apply:
                before_apply()
            versions = {sha: VersionRecord("upstream", DIGEST) for sha in (SHA_A, SHA_B)}
            return tx.apply(plan, new_versions=versions, verifiers=verifiers, now=NOW)

    def installed(self) -> None:
        self.run_tx("claude", "codex", "antigravity", revision=SHA_A)

    def world(self) -> tuple[dict, object]:
        """Everything a transaction may change: destinations, activation and the manifest."""
        manifest = self.paths.manifest.read_text() if self.paths.manifest.exists() else None
        root = str(self.root)
        destinations = {
            path.removeprefix(root): found.replace(root, "<root>") if isinstance(found, str) else found
            for path, found in tree(self.home).items()
            if not Path(path).is_relative_to(self.paths.state) and not Path(path).is_relative_to(self.paths.versions)
            and not self.storage_directory(Path(path))
        }
        destinations = {k: tuple(v.replace(root, "<root>") if isinstance(v, str) else v for v in found)
                        for k, found in destinations.items()}
        return destinations, manifest.replace(root, "<root>") if manifest else None

    def storage_directory(self, path: Path) -> bool:
        """Installer storage directories appear on first use and are never restored away."""
        return path == self.paths.active or any(p.is_relative_to(path) for p in (self.paths.state, self.paths.data))

    def stages(self, operation) -> list[str]:
        """Run `operation` and return every stage it passes, in order."""
        seen = []
        with mock.patch.object(it, "_checkpoint", seen.append):
            operation()
        return seen

    def crash_at(self, stage: str, operation) -> None:
        def checkpoint(reached: str) -> None:
            if reached == stage:
                raise Crash(stage)
        with mock.patch.object(it, "_checkpoint", checkpoint):
            with self.assertRaises(Crash):
                operation()

    def assertNoJournal(self) -> None:
        self.assertFalse(os.path.lexists(self.paths.journal))
        self.assertIsNone(it.pending_recovery(self.paths))


# ---------------------------------------------------------------- applying


class ApplyTest(Sandbox):
    def test_fresh_install_links_verifies_and_commits_the_manifest(self):
        manifest = self.run_tx("codex", revision=SHA_A)
        skill = self.home / ".codex/skills/alpha"
        self.assertEqual(os.readlink(skill), str(self.paths.active_link("codex") / "platforms/codex/skills/alpha"))
        self.assertEqual(os.readlink(self.paths.active_link("codex")), str(self.paths.current))
        self.assertEqual(os.readlink(self.paths.current), str(self.paths.version(SHA_A)))
        self.assertEqual((skill / "SKILL.md").read_text(), "---\nname: alpha\n---\n")
        self.assertEqual(install_state.read_manifest(self.paths), manifest)
        self.assertEqual(manifest.current, SHA_A)
        self.assertEqual(manifest.history, (Activation(SHA_A, "2027-01-01T00:00:00+00:00"),))
        self.assertEqual(manifest.harnesses, {"codex": HarnessRecord("stable")})
        self.assertEqual({e.destination for e in manifest.entries}, {
            str(self.home / ".codex"), str(self.home / ".codex/skills"),
            str(self.home / ".codex/AGENTS.md"), str(skill)})
        self.assertNoJournal()

    def test_update_switches_current_and_reconciles_membership(self):
        self.installed()
        manifest = self.run_tx(revision=SHA_B)
        self.assertEqual(os.readlink(self.paths.current), str(self.paths.version(SHA_B)))
        self.assertFalse(os.path.lexists(self.home / ".codex/skills/alpha"))
        self.assertTrue((self.home / ".codex/skills/beta/SKILL.md").is_file())
        self.assertTrue((self.home / ".claude/skills/gamma/SKILL.md").is_file())
        self.assertFalse(os.path.lexists(self.home / ".claude/agents/code-reviewer.md"))
        self.assertEqual([a.revision for a in manifest.history], [SHA_A, SHA_B])
        self.assertNoJournal()

    def test_repeating_a_healthy_install_writes_nothing(self):
        self.installed()
        before = self.world()
        journal_writes = []
        with mock.patch.object(it._Journal, "write", lambda self: journal_writes.append(1)):
            self.installed()
        self.assertEqual(self.world(), before)
        self.assertEqual(journal_writes, [])

    def test_a_healthy_install_that_fails_a_verifier_is_not_reported_as_success(self):
        self.installed()
        before = self.world()
        with self.assertRaises(it.TransactionAborted) as caught:
            self.run_tx("claude", "codex", "antigravity", revision=SHA_A,
                        verifiers=(lambda: ["settings.json: seeded copy differs"],))
        self.assertIn("seeded copy differs", str(caught.exception))
        self.assertEqual(self.world(), before)

    def test_blocked_plan_is_refused_before_any_write(self):
        (self.home / ".codex").mkdir()
        (self.home / ".codex/AGENTS.md").write_text("personal\n")
        with it.session(self.paths, WRITER) as tx:
            plan = ip.plan(self.paths, tx.manifest, ip.Request(("codex",), (), SHA_A))
            self.assertTrue(plan.blocked)
            with self.assertRaises(ValueError):
                tx.apply(plan, new_versions={SHA_A: VersionRecord("upstream", DIGEST)})
        self.assertFalse(os.path.lexists(self.paths.current))
        self.assertFalse(self.paths.manifest.exists())
        self.assertNoJournal()

    def test_uninstall_removes_links_and_suite_directories_but_keeps_personal_content(self):
        self.installed()
        (self.home / ".codex/skills/mine").mkdir()
        self.run_tx(uninstall=("codex",))
        self.assertFalse(os.path.lexists(self.home / ".codex/AGENTS.md"))
        self.assertFalse(os.path.lexists(self.home / ".codex/skills/alpha"))
        self.assertTrue((self.home / ".codex/skills/mine").is_dir())
        self.assertFalse(os.path.lexists(self.paths.active_link("codex")))
        manifest = install_state.read_manifest(self.paths)
        self.assertNotIn("codex", manifest.harnesses)
        self.assertFalse([e for e in manifest.entries if e.harness == "codex"])
        self.assertTrue((self.home / ".claude/skills/alpha/SKILL.md").is_file())

    def test_adopting_a_real_file_moves_it_to_a_private_backup(self):
        (self.home / ".codex").mkdir()
        (self.home / ".codex/AGENTS.md").write_text("legacy copy\n")
        recognizer = lambda entry, observed: (  # noqa: E731
            ip.Adoptable("legacy copy") if entry.destination.name == "AGENTS.md" else None)
        self.run_tx("codex", revision=SHA_A, recognizers=(recognizer,))
        self.assertTrue(os.path.islink(self.home / ".codex/AGENTS.md"))
        backups = list(self.paths.backups.rglob("*-AGENTS.md"))
        self.assertEqual([b.read_text() for b in backups], ["legacy copy\n"])


class AbortTest(Sandbox):
    """A failure before commit restores every path it touched and exits 3."""

    def test_a_path_changed_after_planning_aborts_and_restores(self):
        self.installed()
        before = self.world()
        intruder = self.home / ".codex/skills/beta"

        def user_edit() -> None:
            intruder.mkdir()

        with self.assertRaises(it.TransactionAborted) as caught:
            self.run_tx(revision=SHA_B, before_apply=user_edit)
        self.assertEqual(caught.exception.exit_code, 3)
        self.assertIn("changed since planning", str(caught.exception))
        intruder.rmdir()
        self.assertEqual(self.world(), before)
        self.assertNoJournal()

    def test_a_redirected_ancestor_at_mutation_time_aborts(self):
        self.installed()
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        skills = self.home / ".codex/skills"

        def redirect() -> None:
            skills.rename(self.root / "moved")
            skills.symlink_to(elsewhere)

        with self.assertRaises(it.TransactionAborted) as caught:
            self.run_tx(revision=SHA_B, before_apply=redirect)
        self.assertIn("ancestor", str(caught.exception))
        self.assertEqual(list(elsewhere.iterdir()), [])
        self.assertNoJournal()

    def test_a_failed_settings_verifier_restores_the_previous_installation(self):
        self.installed()
        before = self.world()
        with self.assertRaises(it.TransactionAborted) as caught:
            self.run_tx(revision=SHA_B, verifiers=(lambda: ["settings.json: seeded copy differs"],))
        self.assertIn("seeded copy differs", str(caught.exception))
        self.assertEqual(self.world(), before)
        self.assertNoJournal()

    def test_a_failed_mutation_restores_the_paths_already_changed(self):
        before = self.world()
        real_symlink = os.symlink
        calls = []

        def failing_symlink(source, destination, *args, **kwargs):
            calls.append(destination)
            if len(calls) == 3:
                raise PermissionError(13, "Permission denied", destination)
            return real_symlink(source, destination, *args, **kwargs)

        with mock.patch.object(it.os, "symlink", failing_symlink):
            with self.assertRaises(it.TransactionAborted) as caught:
                self.run_tx("codex", revision=SHA_A)
        self.assertIn("Permission denied", str(caught.exception))
        self.assertEqual(self.world(), before)
        self.assertNoJournal()


# ---------------------------------------------------------------- interruptions


class InterruptionTest(Sandbox):
    """Crash at every stage of each kind of change; the next session recovers first."""

    def operations(self):
        recognize = lambda entry, observed: (  # noqa: E731
            ip.Adoptable("legacy copy") if entry.destination.name == "AGENTS.md"
            and observed.kind == "file" else None)

        def legacy_file() -> None:
            (self.home / ".codex").mkdir(exist_ok=True)
            (self.home / ".codex/AGENTS.md").write_text("legacy copy\n")

        return {
            "fresh install": (lambda: None, lambda: self.run_tx("claude", "codex", "antigravity", revision=SHA_A)),
            "update": (self.installed, lambda: self.run_tx(revision=SHA_B)),
            "uninstall": (self.installed, lambda: self.run_tx(uninstall=("codex", "antigravity"))),
            "adopt": (legacy_file, lambda: self.run_tx("codex", revision=SHA_A, recognizers=(recognize,))),
        }

    def fresh(self) -> None:
        self.doCleanups()
        self.setUp()

    def expected_worlds(self, prepare, operation) -> tuple[object, object, list[str]]:
        self.fresh()
        prepare()
        before = self.world()
        stages = self.stages(operation)
        return before, self.world(), stages

    def test_every_interrupted_stage_is_restored_or_committed_by_the_next_session(self):
        for name, (prepare, operation) in self.operations().items():
            before, after, stages = self.expected_worlds(prepare, operation)
            self.assertIn("commit:before-manifest", stages)
            for stage in stages:
                with self.subTest(operation=name, stage=stage):
                    self.fresh()
                    prepare()
                    self.crash_at(stage, operation)
                    if stage != "commit:after-journal":
                        self.assertIsNotNone(it.pending_recovery(self.paths))
                    with it.session(self.paths, WRITER):
                        pass
                    committed = stage in ("commit:after-manifest", "commit:after-journal")
                    self.assertEqual(self.world(), after if committed else before)
                    self.assertNoJournal()

    def test_an_interrupted_recovery_finishes_on_the_next_attempt(self):
        _, operation = self.operations()["update"]
        self.fresh()
        self.installed()
        before = self.world()
        crash = "apply:6:after"
        self.crash_at(crash, operation)
        recovery = self.stages(lambda: it.recover(self.paths, WRITER))
        self.assertTrue(any(s.startswith("recover:") for s in recovery))
        for stage in recovery:
            with self.subTest(stage=stage):
                self.fresh()
                self.installed()
                self.crash_at(crash, operation)
                self.crash_at(stage, lambda: it.recover(self.paths, WRITER))
                self.assertEqual(it.recover(self.paths, WRITER),
                                 None if stage == "recover:after-journal" else "restored")
                self.assertEqual(self.world(), before)
                self.assertNoJournal()

    def test_the_new_installation_is_usable_after_recovering(self):
        self.installed()
        self.crash_at("apply:3:after", lambda: self.run_tx(revision=SHA_B))
        self.run_tx(revision=SHA_B)
        self.assertEqual(os.readlink(self.paths.current), str(self.paths.version(SHA_B)))
        self.assertNoJournal()


class UnrecoverableTest(Sandbox):
    """When restoring would overwrite someone else's change, keep everything and exit 4."""

    def interrupted_update(self) -> None:
        self.installed()
        self.crash_at("commit:before-manifest", lambda: self.run_tx(revision=SHA_B))

    def assertPreserved(self, error: it.RecoveryError, *affected: Path) -> None:
        self.assertEqual(error.exit_code, 4)
        self.assertEqual(error.journal, self.paths.journal)
        self.assertTrue(self.paths.journal.is_file())
        for path in affected:
            self.assertIn(str(path), error.affected)
            self.assertIn(str(path), str(error))

    def test_a_user_edit_after_the_crash_is_preserved_with_the_journal(self):
        self.interrupted_update()
        beta = self.home / ".codex/skills/beta"
        beta.unlink()
        beta.write_text("mine\n")
        with self.assertRaises(it.RecoveryError) as caught:
            with it.session(self.paths, WRITER):
                self.fail("a session must not start before recovery")
        self.assertPreserved(caught.exception, beta)
        self.assertEqual(beta.read_text(), "mine\n")
        # Every other path was still restored.
        self.assertEqual(os.readlink(self.paths.current), str(self.paths.version(SHA_A)))
        self.assertTrue(os.path.islink(self.home / ".codex/skills/alpha"))
        # And it stays stopped until someone intervenes.
        with self.assertRaises(it.RecoveryError):
            it.recover(self.paths, WRITER)
        self.assertEqual(beta.read_text(), "mine\n")

    def test_recovery_resumes_once_the_conflict_is_resolved_by_hand(self):
        self.interrupted_update()
        beta = self.home / ".codex/skills/beta"
        beta.unlink()
        beta.write_text("mine\n")
        with self.assertRaises(it.RecoveryError):
            it.recover(self.paths, WRITER)
        beta.unlink()
        self.assertEqual(it.recover(self.paths, WRITER), "restored")
        self.assertNoJournal()

    def test_content_added_to_a_created_directory_is_never_removed(self):
        self.crash_at("commit:before-manifest", lambda: self.run_tx("codex", revision=SHA_A))
        personal = self.home / ".codex/skills/mine"
        personal.mkdir()
        with self.assertRaises(it.RecoveryError) as caught:
            it.recover(self.paths, WRITER)
        self.assertPreserved(caught.exception, self.home / ".codex/skills")
        self.assertTrue(personal.is_dir())

    def test_a_manifest_changed_since_the_crash_stops_recovery(self):
        self.interrupted_update()
        install_state.write_manifest(self.paths, install_state.empty_manifest())
        with self.assertRaises(it.RecoveryError) as caught:
            it.recover(self.paths, WRITER)
        self.assertPreserved(caught.exception, self.paths.manifest)
        self.assertEqual(os.readlink(self.paths.current), str(self.paths.version(SHA_B)))

    def test_a_journal_from_another_installer_is_left_for_that_installer(self):
        self.interrupted_update()
        with self.assertRaises(it.RecoveryError) as caught:
            it.recover(self.paths, OTHER_WRITER)
        self.assertPreserved(caught.exception, self.paths.current)
        self.assertIn(WRITER.revision, str(caught.exception))
        self.assertEqual(os.readlink(self.paths.current), str(self.paths.version(SHA_B)))

    def test_an_unreadable_journal_is_preserved(self):
        self.interrupted_update()
        self.paths.journal.write_text("{not json")
        with self.assertRaises(it.RecoveryError) as caught:
            it.recover(self.paths, WRITER)
        self.assertPreserved(caught.exception)
        self.assertEqual(self.paths.journal.read_text(), "{not json")

    def test_a_record_type_this_installer_does_not_know_stops_recovery(self):
        self.interrupted_update()
        journal = json.loads(self.paths.journal.read_text())
        journal["records"].append({"type": "future", "path": "/tmp/agent-suite.lock"})
        self.paths.journal.write_text(json.dumps(journal))
        with self.assertRaises(it.RecoveryError) as caught:
            it.recover(self.paths, WRITER)
        self.assertIn("'future' is unknown", str(caught.exception))
        self.assertEqual(os.readlink(self.paths.current), str(self.paths.version(SHA_B)))


class TamperedJournalTest(Sandbox):
    """A journal only ever drives changes the transaction itself could have made."""

    def setUp(self) -> None:
        super().setUp()
        self.installed()

    def journal_with(self, record: dict) -> None:
        self.crash_at("apply:0:after", lambda: self.run_tx(revision=SHA_B))
        journal = json.loads(self.paths.journal.read_text())
        journal["records"].append(record)
        self.paths.journal.write_text(json.dumps(journal))

    def assertRefused(self) -> it.RecoveryError:
        journal = self.paths.journal.read_bytes()
        with self.assertRaises(it.RecoveryError) as caught:
            it.recover(self.paths, WRITER)
        self.assertEqual(caught.exception.exit_code, 4)
        self.assertEqual(self.paths.journal.read_bytes(), journal)
        self.assertEqual(os.readlink(self.paths.current), str(self.paths.version(SHA_B)))
        return caught.exception

    def test_a_record_for_a_path_the_transaction_does_not_manage_is_refused(self):
        victim = self.home / "notes.txt"
        victim.write_text("mine\n")
        self.journal_with({"type": "path", "path": str(victim),
                           "before": {"kind": "missing", "link_text": None},
                           "after": {"kind": "file", "link_text": None}})
        self.assertRefused()
        self.assertEqual(victim.read_text(), "mine\n")

    def test_a_backup_outside_the_transactions_backup_directory_is_refused(self):
        secret = self.home / "secret"
        secret.write_text("private\n")
        agents = self.home / ".codex/skills/alpha"  # a managed link
        text = os.readlink(agents)
        self.journal_with({"type": "path", "path": str(agents),
                           "before": {"kind": "file", "link_text": None, "backup": str(secret)},
                           "after": {"kind": "link", "link_text": text}})
        self.assertRefused()
        self.assertEqual(secret.read_text(), "private\n")
        self.assertEqual(os.readlink(agents), text)

    def test_a_directory_record_for_a_managed_link_is_refused(self):
        agents = self.home / ".codex/skills/alpha"  # a managed link, never a directory
        text = os.readlink(agents)
        self.journal_with({"type": "path", "path": str(agents),
                           "before": {"kind": "link", "link_text": text},
                           "after": {"kind": "directory", "link_text": None}})
        self.assertRefused()
        self.assertEqual(os.readlink(agents), text)

    def test_a_file_state_without_a_backup_is_refused_without_a_traceback(self):
        self.journal_with({"type": "path", "path": str(self.paths.current),
                           "before": {"kind": "file", "link_text": None},
                           "after": {"kind": "link", "link_text": str(self.paths.version(SHA_B))}})
        self.assertRefused()


class TamperedTypedRecordTest(TamperedJournalTest):
    """Pin and settings records are bound to the one file each may touch."""

    def test_a_pin_record_is_recovered_only_for_the_named_lock_file(self):
        victim = self.root / "victim.conf"
        victim.write_text("original\n")
        self.journal_with({"type": "pin", "path": str(victim),
                           "before": {"digest": install_lock.digest(b"attacker\n"), "text": "attacker\n"},
                           "after": {"digest": install_lock.digest(b"original\n"), "text": "original\n"}})
        error = self.assertRefused()
        self.assertIn("--lock-file", str(error))
        self.assertEqual(victim.read_text(), "original\n")
        with self.assertRaises(it.RecoveryError):
            it.recover(self.paths, WRITER, lock_file=self.root / "agent-suite.lock")
        self.assertEqual(victim.read_text(), "original\n")

    def test_a_pin_record_recovers_with_its_lock_file(self):
        lock = self.root / "agent-suite.lock"
        lock.write_text("new\n")
        self.journal_with({"type": "pin", "path": str(lock),
                           "before": {"digest": install_lock.digest(b"old\n"), "text": "old\n"},
                           "after": {"digest": install_lock.digest(b"new\n"), "text": "new\n"}})
        self.assertEqual(it.recover(self.paths, WRITER, lock_file=lock), "restored")
        self.assertEqual(lock.read_text(), "old\n")

    def test_a_settings_record_outside_the_claude_settings_file_is_refused(self):
        victim = self.root / "victim.txt"
        victim.write_text("keep me\n")
        self.journal_with({"type": "settings", "path": str(victim),
                           "before": {"kind": "missing", "link_text": None},
                           "digest": hashlib.sha256(b"keep me\n").hexdigest()})
        self.assertRefused()
        self.assertEqual(victim.read_text(), "keep me\n")

    def retire_record(self, path: Path, mode: int, backup: Path | None = None) -> Path:
        self.crash_at("apply:0:after", lambda: self.run_tx(revision=SHA_B))
        journal = json.loads(self.paths.journal.read_text())
        planted = self.paths.backups / journal["transaction"] / "settings.json"
        planted.parent.mkdir(parents=True, exist_ok=True)
        planted.write_bytes(b"payload\n")
        planted.chmod(0o600)
        live = self.home / ".claude/settings.json"  # a retirement only ever follows a settings write
        journal["records"].append({"type": "settings", "path": str(live),
                                   "before": {"kind": "missing", "link_text": None},
                                   "digest": hashlib.sha256(b"payload\n").hexdigest()})
        journal["records"].append({"type": "settings-retire", "path": str(path),
                                   "backup": str(backup or planted), "mode": mode,
                                   "digest": hashlib.sha256(b"payload\n").hexdigest()})
        self.paths.journal.write_text(json.dumps(journal))
        return planted

    def test_a_retire_record_outside_a_claude_package_is_refused(self):
        target = self.home / ".ssh/authorized_keys"
        target.parent.mkdir()
        self.retire_record(target, 0o600)
        self.assertRefused()
        self.assertFalse(target.exists())

    def test_a_retire_record_outside_the_home_directory_is_refused(self):
        target = self.root / "project/claude/.claude/settings.json"
        target.parent.mkdir(parents=True)
        self.retire_record(target, 0o600)
        self.assertRefused()
        self.assertFalse(target.exists())

    def test_a_retire_record_with_special_mode_bits_is_refused(self):
        target = self.home / "dotfiles/claude/.claude/settings.json"
        target.parent.mkdir(parents=True)
        self.retire_record(target, 0o4755)
        self.assertRefused()
        self.assertFalse(target.exists())

    def test_a_retire_record_with_a_foreign_backup_is_refused(self):
        target = self.home / "dotfiles/claude/.claude/settings.json"
        target.parent.mkdir(parents=True)
        elsewhere = self.home / "elsewhere.json"
        elsewhere.write_bytes(b"payload\n")
        elsewhere.chmod(0o600)
        self.retire_record(target, 0o600, backup=elsewhere)
        self.assertRefused()
        self.assertFalse(target.exists())


class StateMigrationTest(Sandbox):
    """A schema 1 manifest, as the first standalone installer wrote it, becomes schema 2 under the lock."""

    def write_schema_1(self) -> dict:
        self.installed()
        document = json.loads(self.paths.manifest.read_text())
        document["schema_version"] = 1
        del document["promotion"]
        document["versions"] = {sha: {"provenance": record["provenance"]}
                                for sha, record in document["versions"].items()}
        self.paths.manifest.write_text(json.dumps(document))
        return document

    def test_a_session_records_each_present_versions_digest_and_writes_schema_2(self):
        import install_bootstrap as ib

        before = self.write_schema_1()
        with it.session(self.paths, WRITER) as tx:
            self.assertEqual(tx.manifest.versions[SHA_A].digest, ib.tree_digest(self.paths.version(SHA_A)))
        after = json.loads(self.paths.manifest.read_text())
        self.assertEqual(after["schema_version"], 2)
        self.assertEqual(after["entries"], before["entries"])
        self.assertEqual(after["versions"][SHA_A]["digest"], ib.tree_digest(self.paths.version(SHA_A)))

    def test_a_missing_version_that_nothing_uses_is_forgotten(self):
        document = self.write_schema_1()
        document["versions"][SHA_B] = {"provenance": "upstream"}
        self.paths.manifest.write_text(json.dumps(document))
        import install_bootstrap as ib
        ib.remove_tree(self.paths.version(SHA_B))
        with it.session(self.paths, WRITER) as tx:
            self.assertNotIn(SHA_B, tx.manifest.versions)

    def test_an_interrupted_migration_leaves_schema_1_and_the_next_session_finishes_it(self):
        self.write_schema_1()
        raw = self.paths.manifest.read_bytes()
        self.crash_at("state:migrate", lambda: it.session(self.paths, WRITER).__enter__())
        self.assertEqual(self.paths.manifest.read_bytes(), raw)
        with it.session(self.paths, WRITER):
            pass
        self.assertEqual(json.loads(self.paths.manifest.read_text())["schema_version"], 2)

    def test_reading_never_migrates(self):
        self.write_schema_1()
        raw = self.paths.manifest.read_bytes()
        self.assertEqual(install_state.read_manifest(self.paths).current, SHA_A)
        self.assertIsNone(it.recover(self.paths, WRITER))
        self.assertEqual(self.paths.manifest.read_bytes(), raw)


class StorageSafetyTest(Sandbox):
    def test_a_regular_file_at_current_is_an_unsafe_path_conflict(self):
        self.paths.current.write_text("not a link\n")
        result = ip.plan(self.paths, install_state.empty_manifest(), ip.Request(("codex",), (), SHA_A))
        self.assertTrue(result.blocked)
        self.assertIn((ip.UNSAFE_PATH, self.paths.current), [(c.kind, c.path) for c in result.conflicts])

    def test_a_linked_backup_directory_is_never_written_through(self):
        outside = self.root / "outside"
        outside.mkdir()
        self.paths.state.mkdir(parents=True)
        os.symlink(outside, self.paths.backups)
        (self.home / ".codex").mkdir()
        (self.home / ".codex/AGENTS.md").write_text("legacy copy\n")
        recognizer = lambda entry, observed: (  # noqa: E731
            ip.Adoptable("legacy copy") if entry.destination.name == "AGENTS.md" else None)
        with self.assertRaises(it.TransactionAborted):
            self.run_tx("codex", revision=SHA_A, recognizers=(recognizer,))
        self.assertEqual(list(outside.iterdir()), [])
        self.assertEqual((self.home / ".codex/AGENTS.md").read_text(), "legacy copy\n")
        self.assertNoJournal()

    def test_a_journal_that_cannot_be_removed_after_commit_is_reported_as_committed(self):
        with mock.patch.object(it._Journal, "remove", side_effect=PermissionError(13, "Permission denied")):
            with self.assertRaises(it.RecoveryError) as caught:
                self.run_tx("codex", revision=SHA_A)
        self.assertIn("committed", str(caught.exception))
        self.assertEqual(install_state.read_manifest(self.paths).current, SHA_A)
        self.assertEqual(it.recover(self.paths, WRITER), "committed")
        self.assertNoJournal()


class JournalTest(Sandbox):
    def test_the_journal_header_names_its_writer(self):
        self.crash_at("apply:0:before", lambda: self.run_tx("codex", revision=SHA_A))
        journal = json.loads(self.paths.journal.read_text())
        self.assertEqual(journal["writer"], {"revision": WRITER.revision, "tree_digest": WRITER.tree_digest})
        self.assertEqual(journal["journal_version"], 1)
        self.assertEqual(journal["records"][0]["type"], "path")

    def test_diagnostics_report_pending_recovery_without_changing_anything(self):
        self.installed()
        self.crash_at("apply:4:after", lambda: self.run_tx(revision=SHA_B))
        world, journal = self.world(), self.paths.journal.read_bytes()
        pending = it.pending_recovery(self.paths)
        self.assertEqual(pending.writer, WRITER)
        self.assertEqual(pending.phase, "applying")
        self.assertIn(str(self.paths.current), pending.affected)
        self.assertEqual(len(pending.affected), 5)
        self.assertEqual((self.world(), self.paths.journal.read_bytes()), (world, journal))

    def test_a_second_operation_cannot_start_while_one_holds_the_lock(self):
        with it.session(self.paths, WRITER):
            with self.assertRaises(install_state.LockHeldError):
                with it.session(self.paths, WRITER):
                    pass

    def test_writer_identity_is_validated(self):
        with self.assertRaises(ValueError):
            it.Writer(revision="abc", tree_digest=WRITER.tree_digest)
        with self.assertRaises(ValueError):
            it.Writer(revision=WRITER.revision, tree_digest="md5:00")


if __name__ == "__main__":
    unittest.main()
