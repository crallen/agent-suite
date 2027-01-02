#!/usr/bin/env python3
"""Tests for stable transitions: activation, history, offline rollback and protected pruning.

    python3 scripts/test_install_transitions.py

Versions are synthetic suite trees sealed in a disposable version store, and
every test uses a disposable HOME; nothing touches Git or the network, so each
rollback here is offline. Interruptions raise `Crash`, a BaseException the
transaction does not catch, at a named stage, as when the process dies.
"""

from __future__ import annotations

import dataclasses
import datetime
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import install_bootstrap as ib  # noqa: E402
import install_plan as ip  # noqa: E402
import install_state  # noqa: E402
import install_transaction as it  # noqa: E402
import install_versions as iv  # noqa: E402
from install_state import HARNESSES, HarnessRecord  # noqa: E402
from test_install_harnesses import make_suite  # noqa: E402

SHA_A = "a" * 40
SHA_B = "b" * 40
SHA_C = "c" * 40
SHA_D = "d" * 40
WRITER = it.Writer(revision="e" * 40, tree_digest="sha256:" + "f" * 64)
NOW = datetime.datetime(2027, 1, 1, tzinfo=datetime.UTC)

# Membership differs between versions so a switch adds and removes links.
MEMBERS = {
    SHA_A: {},
    SHA_B: {"skills": ("beta", "gamma"), "codex": ("beta",), "antigravity": ("beta",),
            "agents": ("security-analyst",)},
    SHA_C: {"skills": ("alpha", "gamma"), "codex": ("gamma",), "antigravity": ("alpha",)},
    SHA_D: {"skills": ("delta",), "codex": ("delta",), "antigravity": ("delta",)},
}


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
        self.addCleanup(self._cleanup, scratch)
        self.root = Path(os.path.realpath(scratch.name))
        self.home = self.root / "home"
        self.home.mkdir()
        self.paths = install_state.resolve_paths({"HOME": str(self.home)})
        self.versions = {}
        for sha, members in MEMBERS.items():
            path = make_suite(self.paths.version(sha), **members)
            ib.seal(path)
            self.versions[sha] = iv.Version(sha, "upstream", path, ib.tree_digest(path))

    def _cleanup(self, scratch: tempfile.TemporaryDirectory) -> None:
        for directory, _, _ in os.walk(scratch.name):
            os.chmod(directory, 0o700)  # sealed versions are read-only
        scratch.cleanup()

    # ------------------------------------------------------------ helpers

    def activate(self, sha: str, install=(), writer=WRITER) -> iv.Transition:
        with it.session(self.paths, writer) as tx:
            return iv.activate(tx, self.versions[sha], install=install, now=NOW)

    def rollback(self, revision: str | None = None) -> iv.Transition:
        with it.session(self.paths, WRITER) as tx:
            return iv.rollback(tx, revision, now=NOW)

    def prune(self, keep: int = iv.KEEP_PREVIOUS, writer=WRITER) -> iv.Survey:
        with it.session(self.paths, writer) as tx:
            return iv.prune(tx, keep=keep)

    def manifest(self) -> install_state.Manifest:
        return install_state.read_manifest(self.paths)

    def history(self) -> list[str]:
        return [a.revision for a in self.manifest().history]

    def skills(self, harness_dir: str) -> set[str]:
        directory = self.home / harness_dir
        return {p.name for p in directory.iterdir() if not p.name.startswith(".")} if directory.is_dir() else set()

    def world(self) -> dict[str, tuple]:
        """Destinations, activation links and the manifest; version contents are fixed."""
        return {k: v for k, v in tree(self.home).items()
                if not Path(k).is_relative_to(self.paths.versions) and Path(k) != self.paths.lock}

    def with_development_codex(self) -> Path:
        """Put codex on a development checkout, reconciled, and return the checkout."""
        checkout = make_suite(self.root / "checkout", skills=("alpha", "dev-only"), codex=("dev-only",))
        with it.session(self.paths, WRITER) as tx:
            harnesses = {**tx.manifest.harnesses, "codex": HarnessRecord("development", str(checkout))}
            manifest = dataclasses.replace(tx.manifest, harnesses=harnesses)
            plan = ip.plan(self.paths, manifest, ip.Request(install=("codex",)))
            self.assertFalse(plan.blocked, plan.conflicts)
            tx.manifest = manifest  # the override is recorded by the same commit
            tx.apply(plan, now=NOW)
        return checkout

    def crash_at(self, stage: str, operation) -> None:
        def checkpoint(reached: str) -> None:
            if reached == stage:
                raise Crash(stage)
        with mock.patch.object(it, "_checkpoint", checkpoint), self.assertRaises(Crash):
            operation()


# ---------------------------------------------------------------- activation


class ActivationTest(Sandbox):
    def test_activation_links_each_harness_through_its_active_link_and_current(self):
        self.activate(SHA_A, install=HARNESSES)
        self.assertEqual(os.readlink(self.paths.current), str(self.paths.version(SHA_A)))
        for harness in HARNESSES:
            self.assertEqual(os.readlink(self.paths.active_link(harness)), str(self.paths.current))
        skill = self.home / ".codex/skills/alpha"
        self.assertEqual(os.readlink(skill), str(self.paths.active_link("codex") / "platforms/codex/skills/alpha"))
        self.assertEqual(os.path.realpath(skill), str(self.paths.version(SHA_A) / "skills/alpha"))

    def test_switching_current_reconciles_every_installed_stable_harness(self):
        self.activate(SHA_A, install=HARNESSES)
        transition = self.activate(SHA_B)  # no harness named
        self.assertEqual(transition.plan.harnesses, HARNESSES)
        self.assertEqual(os.readlink(self.paths.current), str(self.paths.version(SHA_B)))
        self.assertEqual(self.skills(".codex/skills"), {"beta"})
        self.assertEqual(self.skills(".claude/skills"), {"beta", "gamma"})
        self.assertEqual(self.skills(".claude/agents"), {"security-analyst.md"})
        self.assertEqual(self.manifest().current, SHA_B)
        self.assertEqual({e.source.value for e in self.manifest().entries}, {SHA_B})

    def test_the_activated_version_is_recorded_with_provenance_and_digest(self):
        self.activate(SHA_A, install=("codex",))
        record = self.manifest().versions[SHA_A]
        self.assertEqual((record.provenance, record.digest), ("upstream", self.versions[SHA_A].digest))

    def test_a_blocked_activation_writes_nothing(self):
        self.activate(SHA_A, install=HARNESSES)
        (self.home / ".codex/skills/beta").write_text("personal")  # B needs this path
        before = self.world()
        with self.assertRaises(iv.ActivationBlocked) as raised:
            self.activate(SHA_B)
        self.assertEqual(raised.exception.exit_code, 1)
        self.assertEqual(self.world(), before)
        self.assertEqual(self.manifest().current, SHA_A)

    def test_a_version_changed_after_verification_is_not_activated(self):
        self.activate(SHA_A, install=("codex",))
        path = self.paths.version(SHA_B)
        os.chmod(path, 0o700)
        (path / "extra").write_text("tampered")
        before = self.world()
        with self.assertRaises(iv.RevisionRejected):
            self.activate(SHA_B)
        self.assertEqual(self.world(), before)

    def test_switching_current_leaves_a_development_override_alone(self):
        self.activate(SHA_A, install=HARNESSES)
        checkout = self.with_development_codex()
        codex_before = {k: v for k, v in tree(self.home / ".codex").items()}
        transition = self.activate(SHA_B)
        self.assertNotIn("codex", transition.plan.harnesses)
        self.assertEqual(os.readlink(self.paths.active_link("codex")), str(checkout))
        self.assertEqual(tree(self.home / ".codex"), codex_before)
        self.assertEqual(self.manifest().harnesses["codex"], HarnessRecord("development", str(checkout)))
        self.assertEqual(self.skills(".claude/skills"), {"beta", "gamma"})

    def test_activation_never_prunes(self):
        for sha in (SHA_A, SHA_B, SHA_C, SHA_D):
            self.activate(sha, install=("codex",))
        self.assertEqual({p.name for p in self.paths.versions.iterdir()}, set(MEMBERS))
        self.assertEqual(set(self.manifest().versions), set(MEMBERS))


class HistoryTest(Sandbox):
    def test_each_successful_switch_appends_one_activation(self):
        self.activate(SHA_A, install=("codex",))
        self.activate(SHA_B)
        self.activate(SHA_B)  # unchanged: a repair, not an activation
        self.activate(SHA_C)
        self.assertEqual(self.history(), [SHA_A, SHA_B, SHA_C])
        self.assertEqual(self.manifest().history[-1].activated_at, NOW.isoformat(timespec="seconds"))

    def test_a_failed_switch_is_not_recorded(self):
        self.activate(SHA_A, install=("codex",))
        with self.assertRaises(it.TransactionAborted):
            with it.session(self.paths, WRITER) as tx:
                iv.activate(tx, self.versions[SHA_B], verifiers=[lambda: ["synthetic failure"]], now=NOW)
        self.assertEqual(self.history(), [SHA_A])
        self.assertEqual(os.readlink(self.paths.current), str(self.paths.version(SHA_A)))

    def test_previous_activation_skips_the_current_revision(self):
        manifest = install_state.Manifest(current=SHA_A, history=(
            install_state.Activation(SHA_B, "2027-01-01T00:00:00+00:00"),
            install_state.Activation(SHA_A, "2027-01-01T00:00:01+00:00")))
        self.assertEqual(install_state.previous_activation(manifest), SHA_B)
        self.assertIsNone(install_state.previous_activation(install_state.Manifest()))


# ---------------------------------------------------------------- rollback


class RollbackTest(Sandbox):
    def test_rollback_needs_a_previous_activation(self):
        self.activate(SHA_A, install=("codex",))
        with self.assertRaises(iv.NoRollbackTarget):
            self.rollback()

    def test_rollback_restores_the_previous_activation_and_membership_both_ways(self):
        self.activate(SHA_A, install=HARNESSES)
        installed_a = self.world()
        self.activate(SHA_B)
        self.rollback()
        self.assertEqual(os.readlink(self.paths.current), str(self.paths.version(SHA_A)))
        self.assertEqual(self.skills(".codex/skills"), {"alpha"})  # beta removed, alpha restored
        self.assertEqual(self.skills(".claude/agents"), {"code-reviewer.md"})
        destinations = {k: v for k, v in self.world().items() if not Path(k).is_relative_to(self.paths.state)}
        self.assertEqual(destinations, {k: v for k, v in installed_a.items()
                                        if not Path(k).is_relative_to(self.paths.state)})
        self.assertEqual(self.history(), [SHA_A, SHA_B, SHA_A])
        self.rollback()  # the previous activation is now B
        self.assertEqual(self.manifest().current, SHA_B)
        self.assertEqual(self.skills(".codex/skills"), {"beta"})

    def test_rollback_to_a_specific_retained_version(self):
        for sha in (SHA_A, SHA_B, SHA_C):
            self.activate(sha, install=("codex",) if sha == SHA_A else ())
        self.rollback(SHA_A)
        self.assertEqual(self.manifest().current, SHA_A)
        self.assertEqual(self.skills(".codex/skills"), {"alpha"})

    def test_rollback_works_offline_from_recorded_state_only(self):
        self.activate(SHA_A, install=("codex",))
        self.activate(SHA_B)
        self.assertFalse(self.paths.cache.exists())  # no Git cache or remote exists at all
        with mock.patch.object(iv, "_git", side_effect=AssertionError("network or Git used")):
            self.rollback()
        self.assertEqual(self.manifest().current, SHA_A)

    def test_rollback_refuses_an_unretained_or_changed_version(self):
        self.activate(SHA_A, install=("codex",))
        self.activate(SHA_B)
        before = self.world()
        with self.assertRaises(iv.RevisionUnavailable):
            self.rollback(SHA_D)  # materialized but never recorded
        with self.assertRaises(iv.VersionError):
            self.rollback("main")
        path = self.paths.version(SHA_A)
        os.chmod(path, 0o700)
        (path / "extra").write_text("tampered")
        with self.assertRaises(iv.RevisionRejected):
            self.rollback()
        self.assertEqual(self.world(), before)

    def test_rollback_preserves_development_overrides(self):
        self.activate(SHA_A, install=HARNESSES)
        self.activate(SHA_B)
        checkout = self.with_development_codex()
        codex_before = tree(self.home / ".codex")
        self.rollback()
        self.assertEqual(self.manifest().current, SHA_A)
        self.assertEqual(os.readlink(self.paths.active_link("codex")), str(checkout))
        self.assertEqual(tree(self.home / ".codex"), codex_before)
        self.assertEqual(self.skills(".claude/skills"), {"alpha", "beta"})


# ---------------------------------------------------------------- interruption


class InterruptedActivationTest(Sandbox):
    def test_a_crash_after_switching_current_is_restored_by_the_next_session(self):
        self.activate(SHA_A, install=HARNESSES)
        before = self.world()
        self.crash_at("apply:0:after", lambda: self.activate(SHA_B))  # step 0 switches current
        self.assertEqual(os.readlink(self.paths.current), str(self.paths.version(SHA_B)))
        self.assertIsNotNone(it.pending_recovery(self.paths))
        self.assertEqual(it.recover(self.paths, WRITER), "restored")
        self.assertEqual(self.world(), before)
        self.activate(SHA_B)
        self.assertEqual(self.history(), [SHA_A, SHA_B])

    def test_a_crash_midway_through_membership_is_restored(self):
        self.activate(SHA_A, install=HARNESSES)
        before = self.world()
        stages = []
        with mock.patch.object(it, "_checkpoint", stages.append):
            self.activate(SHA_B)
        self.rollback()
        applied = [s for s in stages if s.startswith("apply:") and s.endswith(":after")]
        middle = applied[len(applied) // 2]
        self.crash_at(middle, lambda: self.activate(SHA_B))
        with it.session(self.paths, WRITER) as tx:  # a session recovers first
            self.assertEqual(tx.manifest.current, SHA_A)
        after_rollback = self.world()
        self.assertEqual({k: v for k, v in after_rollback.items() if not Path(k).is_relative_to(self.paths.state)},
                         {k: v for k, v in before.items() if not Path(k).is_relative_to(self.paths.state)})

    def test_a_crash_after_the_manifest_commit_keeps_the_activation(self):
        self.activate(SHA_A, install=("codex",))
        self.crash_at("commit:after-manifest", lambda: self.activate(SHA_B))
        self.assertEqual(it.recover(self.paths, WRITER), "committed")
        self.assertEqual(self.manifest().current, SHA_B)
        self.assertEqual(self.history(), [SHA_A, SHA_B])
        self.assertEqual(self.skills(".codex/skills"), {"beta"})


# ---------------------------------------------------------------- pruning


class PruneTest(Sandbox):
    def activated(self, *shas: str) -> None:
        for index, sha in enumerate(shas):
            self.activate(sha, install=("codex",) if index == 0 else ())

    def test_retention_keeps_current_and_two_previous_activations(self):
        self.activated(SHA_A, SHA_B, SHA_C, SHA_D)
        found = iv.survey(self.paths, self.manifest())
        self.assertEqual(found.of(iv.REMOVE), (SHA_A,))
        self.assertEqual(set(found.of(iv.KEEP)), {SHA_B, SHA_C, SHA_D})
        reasons = {v.sha: v.reasons for v in found.versions}
        self.assertIn("current", reasons[SHA_D])
        self.assertIn("recent activation", reasons[SHA_B])

    def test_prune_removes_a_sealed_inactive_version_and_its_record(self):
        self.activated(SHA_A, SHA_B, SHA_C, SHA_D)
        self.assertEqual(os.stat(self.paths.version(SHA_A)).st_mode & 0o777, ib.SEALED_DIRECTORY)
        found = self.prune()
        self.assertEqual(found.of(iv.REMOVE), (SHA_A,))
        self.assertFalse(os.path.lexists(self.paths.version(SHA_A)))
        self.assertNotIn(SHA_A, self.manifest().versions)
        self.assertEqual(self.history(), [SHA_A, SHA_B, SHA_C, SHA_D])  # history is kept
        self.assertEqual(sorted(p.name for p in self.paths.versions.iterdir()), [SHA_B, SHA_C, SHA_D])
        self.assertEqual(self.prune().of(iv.REMOVE), ())

    def test_a_survey_writes_nothing(self):
        self.activated(SHA_A, SHA_B, SHA_C, SHA_D)
        before = tree(self.root)
        iv.survey(self.paths, self.manifest(), keep=0)
        self.assertEqual(tree(self.root), before)

    def test_history_revisions_within_retention_follow_keep(self):
        self.activated(SHA_A, SHA_B, SHA_C, SHA_D)
        self.assertEqual(set(self.prune(keep=0).of(iv.REMOVE)), {SHA_A, SHA_B, SHA_C})
        self.assertEqual(set(self.manifest().versions), {SHA_D})

    def test_the_cli_target_running_installer_and_journal_writer_are_protected(self):
        self.activated(SHA_A, SHA_B, SHA_C, SHA_D)
        os.symlink(str(self.paths.version(SHA_A)), self.paths.cli)
        found = iv.survey(self.paths, self.manifest(), keep=0, writers=(SHA_B,))
        reasons = {v.sha: v.reasons for v in found.versions}
        self.assertEqual(reasons[SHA_A], ("cli",))
        self.assertEqual(reasons[SHA_B], ("running installer",))
        self.assertEqual(found.of(iv.REMOVE), (SHA_C,))

        writer = it.Writer(SHA_C, self.versions[SHA_C].digest)
        self.crash_at("apply:0:after", lambda: self.activate(SHA_A, writer=writer))
        found = iv.survey(self.paths, self.manifest(), keep=0)
        self.assertIn("journal writer", {v.sha: v.reasons for v in found.versions}[SHA_C])

    def test_an_unreadable_journal_protects_every_version(self):
        self.activated(SHA_A, SHA_B, SHA_C, SHA_D)
        self.paths.journal.write_text("{not json")
        self.assertEqual(iv.survey(self.paths, self.manifest(), keep=0).of(iv.REMOVE), ())

    def test_unrecorded_staging_and_changed_versions_are_left_in_place(self):
        self.activated(SHA_C, SHA_D)  # A and B are materialized but unrecorded
        staging = self.paths.versions / f".staging-{SHA_A}-0123456789abcdef"
        staging.mkdir()
        (self.paths.versions / "notes").write_text("not a version")
        self.activate(SHA_A)
        self.activate(SHA_D)  # history C, D, A, D: retention keeps D, A and C
        path = self.paths.version(SHA_C)
        found = self.prune(keep=0)
        self.assertEqual(found.of(iv.SKIP), (SHA_B,))
        self.assertEqual(set(found.of(iv.REMOVE)), {SHA_A, SHA_C})
        self.assertFalse(os.path.lexists(path))
        self.assertTrue(self.paths.version(SHA_B).is_dir())
        self.assertTrue(staging.is_dir())
        self.assertTrue((self.paths.versions / "notes").is_file())

        self.activate(SHA_B)
        self.activate(SHA_D)
        os.chmod(self.paths.version(SHA_B), 0o700)
        (self.paths.version(SHA_B) / "extra").write_text("tampered")
        found = self.prune(keep=0)
        self.assertEqual(found.of(iv.SKIP), (SHA_B,))
        self.assertIn("changed since it was recorded", found.versions[0].reasons)
        self.assertTrue(self.paths.version(SHA_B).is_dir())

    def test_a_recorded_version_whose_directory_is_gone_is_forgotten(self):
        self.activated(SHA_A, SHA_B)
        ib.remove_tree(self.paths.version(SHA_A))
        found = self.prune(keep=0)
        self.assertEqual(found.of(iv.FORGET), (SHA_A,))
        self.assertEqual(set(self.manifest().versions), {SHA_B})

    def test_an_interrupted_prune_is_finished_by_the_next(self):
        self.activated(SHA_A, SHA_B, SHA_C, SHA_D)
        with mock.patch.object(ib, "remove_tree", side_effect=Crash("after rename")), self.assertRaises(Crash):
            self.prune()
        leftovers = [p.name for p in self.paths.versions.iterdir() if p.name.startswith(".pruning-")]
        self.assertEqual(len(leftovers), 1)
        self.assertIn(SHA_A, self.manifest().versions)  # records drop only after removal
        found = self.prune()
        self.assertEqual(found.of(iv.FORGET), (SHA_A,))
        self.assertEqual(sorted(p.name for p in self.paths.versions.iterdir()), [SHA_B, SHA_C, SHA_D])
        self.assertNotIn(SHA_A, self.manifest().versions)

    def test_a_development_override_keeps_its_stable_revisions(self):
        self.activate(SHA_A, install=HARNESSES)
        checkout = self.with_development_codex()
        for sha in (SHA_B, SHA_C, SHA_D):
            self.activate(sha)
        self.prune(keep=0)
        self.assertTrue(checkout.is_dir())
        self.assertEqual(os.readlink(self.paths.active_link("codex")), str(checkout))
        self.assertEqual(set(self.manifest().versions), {SHA_D})


class RecordTest(Sandbox):
    def test_record_refuses_to_move_current_or_history(self):
        self.activate(SHA_A, install=("codex",))
        with it.session(self.paths, WRITER) as tx:
            with self.assertRaises(ValueError):
                tx.record(dataclasses.replace(tx.manifest, current=None))
            with self.assertRaises(ValueError):
                tx.record(dataclasses.replace(tx.manifest, history=()))


if __name__ == "__main__":
    unittest.main()
