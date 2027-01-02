#!/usr/bin/env python3
"""Tests for per-harness development overrides.

    python3 scripts/test_install_dev.py

Each test has a disposable HOME with synthetic stable versions and a
disposable Git checkout of a synthetic suite; Git runs with no global or
system configuration. Nothing touches the network.
"""

from __future__ import annotations

import datetime
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import install_bootstrap as ib  # noqa: E402
import install_dev as dev  # noqa: E402
import install_plan as ip  # noqa: E402
import install_state  # noqa: E402
import install_transaction as it  # noqa: E402
import install_versions as iv  # noqa: E402
from install_state import HARNESSES, HarnessRecord  # noqa: E402
from test_install_harnesses import make_suite, write  # noqa: E402
from test_install_transitions import tree  # noqa: E402

SHA_A = "a" * 40
SHA_B = "b" * 40
WRITER = it.Writer(revision="e" * 40, tree_digest="sha256:" + "f" * 64)
NOW = datetime.datetime(2027, 1, 1, tzinfo=datetime.UTC)

STABLE = {
    SHA_A: {"skills": ("alpha", "beta"), "codex": ("alpha", "beta"), "antigravity": ("alpha", "beta")},
    SHA_B: {"skills": ("alpha", "gamma"), "codex": ("alpha", "gamma"), "antigravity": ("alpha", "gamma")},
}
GIT_ENVIRONMENT = {
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.com",
}


def git(repository: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(repository), *args], capture_output=True, check=True)
    return result.stdout.decode().strip()


def make_checkout(root: Path, **members) -> Path:
    """A committed suite checkout on branch main, recognizable by the suite's own markers."""
    make_suite(root, **members)
    write(root / "scripts/validate-config.py", "# validator\n")
    git(root, "init", "--quiet", "--initial-branch=main")
    git(root, "add", "-A")
    git(root, "commit", "--quiet", "-m", "suite")
    return root


class Sandbox(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch.dict(os.environ, GIT_ENVIRONMENT)
        patcher.start()
        self.addCleanup(patcher.stop)
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self._cleanup, scratch)
        self.root = Path(os.path.realpath(scratch.name))
        self.home = self.root / "home"
        self.home.mkdir()
        self.paths = install_state.resolve_paths({"HOME": str(self.home)})
        self.versions = {}
        for sha, members in STABLE.items():
            path = make_suite(self.paths.version(sha), **members)
            ib.seal(path)
            self.versions[sha] = iv.Version(sha, "upstream", path, ib.tree_digest(path))
        self.checkout = make_checkout(self.root / "projects/agent-suite", skills=("alpha", "dev-only"),
                                      codex=("alpha", "dev-only"), antigravity=("alpha",))
        self.activate(SHA_A, install=HARNESSES)

    def _cleanup(self, scratch: tempfile.TemporaryDirectory) -> None:
        for directory, _, _ in os.walk(scratch.name):
            os.chmod(directory, 0o700)
        scratch.cleanup()

    # ------------------------------------------------------------ helpers

    def activate(self, sha: str, install=()) -> None:
        with it.session(self.paths, WRITER) as tx:
            iv.activate(tx, self.versions[sha], install=install, now=NOW)

    def enable(self, harness: str = "codex", source: Path | None = None) -> dev.Change:
        with it.session(self.paths, WRITER) as tx:
            return dev.enable(tx, harness, source or self.checkout, now=NOW)

    def disable(self, harness: str = "codex") -> dev.Change:
        with it.session(self.paths, WRITER) as tx:
            return dev.disable(tx, harness, now=NOW)

    def reconcile(self, harness: str = "codex") -> dev.Change:
        with it.session(self.paths, WRITER) as tx:
            return dev.reconcile(tx, harness, now=NOW)

    def manifest(self) -> install_state.Manifest:
        return install_state.read_manifest(self.paths)

    def diagnosis(self, harness: str = "codex") -> dev.Diagnosis:
        (found,) = dev.diagnose(self.paths, self.manifest(), (harness,))
        return found

    def codex_skills(self) -> set[str]:
        return {p.name for p in (self.home / ".codex/skills").iterdir()}

    def harness_world(self, directory: str) -> dict[str, tuple]:
        return tree(self.home / directory)

    def world(self) -> dict[str, tuple]:
        return {k: v for k, v in tree(self.home).items()
                if not Path(k).is_relative_to(self.paths.versions) and Path(k) != self.paths.lock}


# ---------------------------------------------------------------- enabling


class Enable(Sandbox):
    def test_enable_points_only_that_harness_at_the_checkout(self):
        claude_before = self.harness_world(".claude")
        change = self.enable()
        self.assertEqual(os.readlink(self.paths.active_link("codex")), str(self.checkout))
        self.assertEqual(os.readlink(self.paths.active_link("claude")), str(self.paths.current))
        self.assertEqual(self.codex_skills(), {"alpha", "dev-only"})
        self.assertEqual(os.path.realpath(self.home / ".codex/skills/dev-only"),
                         str(self.checkout / "skills/dev-only"))
        self.assertEqual(self.harness_world(".claude"), claude_before)
        self.assertEqual(self.manifest().harnesses["codex"], HarnessRecord("development", str(self.checkout)))
        self.assertIsNone(change.warning)

    def test_enable_changes_neither_current_nor_history(self):
        before = self.manifest()
        self.enable()
        after = self.manifest()
        self.assertEqual((after.current, after.history), (before.current, before.history))
        self.assertEqual(os.readlink(self.paths.current), str(self.paths.version(SHA_A)))

    def test_edits_to_a_linked_skill_show_up_without_reconciling(self):
        self.enable()
        (self.checkout / "skills/alpha/SKILL.md").write_text("edited\n")
        self.assertEqual((self.home / ".codex/skills/alpha/SKILL.md").read_text(), "edited\n")

    def test_enable_from_a_subdirectory_records_the_checkout_root(self):
        self.enable(source=self.checkout / "skills")
        self.assertEqual(self.manifest().harnesses["codex"].source, str(self.checkout))

    def test_enable_installs_an_uninstalled_harness_in_development(self):
        with it.session(self.paths, WRITER) as tx:
            tx.apply(ip.plan(self.paths, tx.manifest, ip.Request(uninstall=("codex",))), now=NOW)
        self.enable()
        self.assertEqual(self.manifest().harnesses["codex"].mode, "development")
        self.assertEqual(self.codex_skills(), {"alpha", "dev-only"})

    def test_invalid_sources_are_refused_before_anything_is_written(self):
        plain = self.root / "plain"
        plain.mkdir()
        other = self.root / "other"
        other.mkdir()
        git(other, "init", "--quiet")
        before = self.world()
        for source, reason in ((plain, "not inside a Git work tree"),
                               (other, "lacks skills, platforms/claude, scripts/validate-config.py"),
                               (self.root / "missing", "does not exist"),
                               (Path("relative/checkout"), "absolute path")):
            with self.subTest(source=source), self.assertRaises(dev.InvalidCheckout) as raised:
                self.enable(source=source)
            self.assertIn(reason, str(raised.exception))
            self.assertEqual(raised.exception.exit_code, 2)
        self.assertEqual(self.world(), before)

    def test_a_conflict_blocks_enable_and_writes_nothing(self):
        write(self.home / ".codex/skills/dev-only/SKILL.md", "personal\n")
        before = self.world()
        with self.assertRaises(dev.OverrideBlocked) as raised:
            self.enable()
        self.assertEqual(raised.exception.plan.conflicts[0].kind, ip.REAL_ENTRY)
        self.assertEqual(self.world(), before)

    def test_a_dry_run_plan_writes_nothing(self):
        before = self.world()
        plan = dev.plan_enable(self.paths, self.manifest(), "codex", dev.inspect_checkout(self.checkout))
        self.assertEqual({a.path.name for a in plan.changes if a.kind == ip.CREATE_LINK}, {"dev-only"})
        self.assertEqual(plan.harnesses, ("codex",))
        self.assertEqual(self.world(), before)

    def test_the_installer_never_writes_to_the_checkout(self):
        (self.checkout / "notes.txt").write_text("untracked\n")
        before = tree(self.checkout)
        self.enable()
        dev.diagnose(self.paths, self.manifest())
        self.reconcile()
        self.disable()
        self.assertEqual(tree(self.checkout), before)


# ---------------------------------------------------------------- nested Git directories


class NestedGitDirectory(Sandbox):
    def nested_checkout(self) -> tuple[Path, Path]:
        """A suite checkout whose Git data lives in a parent dotfiles repository, as a submodule's does."""
        parent = self.root / "dotfiles"
        parent.mkdir()
        git(parent, "init", "--quiet")
        git_dir = parent / ".git/modules/agent-suite"
        checkout = parent / "agent-suite"
        make_suite(checkout, skills=("alpha",), codex=("alpha",))
        write(checkout / "scripts/validate-config.py")
        git_dir.parent.mkdir(parents=True)
        git(parent, "init", "--quiet", f"--separate-git-dir={git_dir}", str(checkout))
        git(checkout, "add", "-A")
        git(checkout, "commit", "--quiet", "-m", "suite")
        return checkout, git_dir

    def test_enable_warns_with_the_resolved_git_directory_and_relocation(self):
        checkout, git_dir = self.nested_checkout()
        self.assertTrue((checkout / ".git").is_file())
        change = self.enable(source=checkout)
        warning = change.warning
        self.assertIsNotNone(warning)
        self.assertEqual(warning.git_dir, git_dir)
        self.assertEqual(warning.parent, self.root / "dotfiles")
        self.assertIn(str(git_dir), warning.guidance)
        self.assertIn("git clone", warning.guidance)
        self.assertEqual(self.diagnosis().to_json()["nested_git_dir"]["git_dir"], str(git_dir))

    def test_a_worktree_of_a_nested_checkout_is_warned_about_too(self):
        checkout, git_dir = self.nested_checkout()
        worktree = self.root / "worktree"
        git(checkout, "worktree", "add", "--quiet", str(worktree))
        found = dev.inspect_checkout(worktree)
        self.assertIsNotNone(found.nested)
        self.assertTrue(found.nested.git_dir.is_relative_to(git_dir))

    def test_standalone_clones_and_their_worktrees_are_not_warned_about(self):
        worktree = self.root / "worktree"
        git(self.checkout, "worktree", "add", "--quiet", str(worktree))
        self.assertIsNone(dev.inspect_checkout(self.checkout).nested)
        self.assertIsNone(dev.inspect_checkout(worktree).nested)


# ---------------------------------------------------------------- diagnostics and reconciliation


class Diagnose(Sandbox):
    def test_a_fresh_override_is_healthy_with_its_revision_and_branch(self):
        self.enable()
        found = self.diagnosis()
        self.assertEqual((found.mode, found.health, found.source), ("development", dev.HEALTHY, str(self.checkout)))
        self.assertEqual(found.revision, git(self.checkout, "rev-parse", "HEAD"))
        self.assertEqual(found.checkout.branch, "main")
        self.assertFalse(found.checkout.dirty)

    def test_stable_and_uninstalled_harnesses_report_their_mode(self):
        self.enable()
        stable, = dev.diagnose(self.paths, self.manifest(), ("claude",))
        self.assertEqual((stable.mode, stable.revision, stable.health), ("stable", SHA_A, dev.HEALTHY))
        with it.session(self.paths, WRITER) as tx:
            tx.apply(ip.plan(self.paths, tx.manifest, ip.Request(uninstall=("antigravity",))), now=NOW)
        gone, = dev.diagnose(self.paths, self.manifest(), ("antigravity",))
        self.assertEqual((gone.mode, gone.healthy), ("uninstalled", None))

    def test_uncommitted_changes_are_reported_dirty(self):
        self.enable()
        (self.checkout / "skills/alpha/SKILL.md").write_text("edited\n")
        (self.checkout / "scratch.txt").write_text("new\n")
        found = self.diagnosis()
        self.assertTrue(found.checkout.dirty)
        self.assertEqual(found.checkout.changes, 2)
        self.assertTrue(found.to_json()["dirty"])

    def test_status_in_the_checkout_never_runs_its_file_system_monitor(self):
        self.enable()
        marker = self.root / "monitor-ran"
        monitor = self.root / "monitor.sh"
        monitor.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
        monitor.chmod(0o755)
        git(self.checkout, "config", "core.fsmonitor", str(monitor))
        (self.checkout / "scratch.txt").write_text("new\n")
        found = self.diagnosis()
        self.assertFalse(marker.exists())
        self.assertEqual(found.checkout.changes, 1)
        dev.inspect_checkout(self.checkout)
        self.assertFalse(marker.exists())

    def test_a_checkout_with_a_clean_filter_is_not_inspected_for_changes(self):
        self.enable()
        marker = self.root / "filter-ran"
        git(self.checkout, "config", "filter.mark.clean", f"touch '{marker}'; cat")
        (self.checkout / ".gitattributes").write_text("*.md filter=mark\n")
        (self.checkout / "skills/alpha/SKILL.md").write_text("edited\n")
        found = self.diagnosis()
        self.assertFalse(marker.exists())
        self.assertIsNone(found.checkout.changes)
        self.assertIsNone(found.to_json()["dirty"])

    def test_a_submodule_with_a_clean_filter_is_not_inspected(self):
        self.enable()
        marker = self.root / "submodule-filter-ran"
        sub = self.root / "sub"
        sub.mkdir()
        git(sub, "init", "--quiet")
        (sub / "notes.md").write_text("one\n")
        (sub / ".gitattributes").write_text("*.md filter=mark\n")
        git(sub, "add", "-A")
        git(sub, "commit", "--quiet", "-m", "sub")
        git(self.checkout, "-c", "protocol.file.allow=always", "submodule", "add", "--quiet", str(sub), "vendor/sub")
        git(self.checkout, "commit", "--quiet", "-m", "add submodule")
        git(self.checkout / "vendor/sub", "config", "filter.mark.clean", f"touch '{marker}'; cat")
        (self.checkout / "vendor/sub/notes.md").write_text("two\n")
        self.diagnosis()
        dev.inspect_checkout(self.checkout)
        self.assertFalse(marker.exists())

    def test_a_branch_switch_shows_drift_until_reconciled(self):
        self.enable()
        git(self.checkout, "switch", "--quiet", "-c", "feature")
        os.unlink(self.checkout / "platforms/codex/skills/dev-only")
        write(self.checkout / "skills/gamma/SKILL.md", "---\nname: gamma\n---\n")
        (self.checkout / "platforms/codex/skills/gamma").symlink_to("../../../skills/gamma")
        git(self.checkout, "add", "-A")
        git(self.checkout, "commit", "--quiet", "-m", "feature")
        claude_before = self.harness_world(".claude")

        found = self.diagnosis()
        self.assertEqual(found.health, dev.DRIFT)
        self.assertEqual(found.revision, git(self.checkout, "rev-parse", "HEAD"))
        self.assertEqual(found.checkout.branch, "feature")
        self.assertIn("repair --harness codex", found.remedy)

        self.reconcile()
        self.assertEqual(self.codex_skills(), {"alpha", "gamma"})
        self.assertEqual(self.diagnosis().health, dev.HEALTHY)
        self.assertEqual(self.harness_world(".claude"), claude_before)

    def test_a_missing_checkout_is_a_broken_override_offering_stable(self):
        self.enable()
        os.rename(self.checkout, self.root / "moved")
        found = self.diagnosis()
        self.assertEqual(found.health, dev.BROKEN_OVERRIDE)
        self.assertFalse(found.healthy)
        self.assertIn("dev disable codex", found.remedy)
        before = self.world()
        with self.assertRaises(dev.BrokenOverride) as raised:
            self.reconcile()
        self.assertIn("dev disable codex", str(raised.exception))
        self.assertEqual(self.world(), before)
        self.assertEqual(self.manifest().harnesses["codex"].mode, "development")

    def test_a_checkout_that_stopped_being_the_suite_is_a_broken_override(self):
        self.enable()
        os.unlink(self.checkout / "scripts/validate-config.py")
        self.assertEqual(self.diagnosis().health, dev.BROKEN_OVERRIDE)

    def test_reconcile_refuses_a_stable_harness(self):
        with self.assertRaises(dev.DevError):
            self.reconcile()


# ---------------------------------------------------------------- disabling


class Disable(Sandbox):
    def test_disable_removes_dev_only_links_and_restores_stable_membership(self):
        self.enable()
        claude_before = self.harness_world(".claude")
        before = self.manifest()
        self.disable()
        self.assertEqual(self.codex_skills(), {"alpha", "beta"})
        self.assertEqual(os.readlink(self.paths.active_link("codex")), str(self.paths.current))
        self.assertEqual(os.path.realpath(self.home / ".codex/skills/beta"),
                         str(self.paths.version(SHA_A) / "skills/beta"))
        after = self.manifest()
        self.assertEqual(after.harnesses["codex"], HarnessRecord("stable"))
        self.assertEqual((after.current, after.history), (before.current, before.history))
        self.assertTrue(all(e.source.kind == "revision" for e in after.entries))
        self.assertEqual(self.harness_world(".claude"), claude_before)

    def test_disable_works_with_the_checkout_gone(self):
        self.enable()
        os.rename(self.checkout, self.root / "moved")
        self.disable()
        self.assertEqual(self.codex_skills(), {"alpha", "beta"})
        self.assertEqual(self.diagnosis().health, dev.HEALTHY)

    def test_disable_leaves_a_personal_skill_beside_the_dev_links(self):
        self.enable()
        write(self.home / ".codex/skills/personal/SKILL.md", "mine\n")
        self.disable()
        self.assertEqual(self.codex_skills(), {"alpha", "beta", "personal"})

    def test_disabling_a_stable_harness_is_a_no_op(self):
        before = self.world()
        self.assertIsNone(self.disable().plan)
        self.assertEqual(self.world(), before)

    def test_without_a_stable_version_the_remedy_is_uninstall_not_disable(self):
        self.home = self.root / "dev-only-home"
        self.home.mkdir()
        self.paths = install_state.resolve_paths({"HOME": str(self.home)})
        self.enable()
        self.assertIsNone(self.manifest().current)
        with self.assertRaises(dev.DevError) as raised:
            self.disable()
        self.assertIn("agent-suite uninstall --harness codex", str(raised.exception))
        self.assertNotIn("dev disable", str(raised.exception))
        os.rename(self.checkout, self.root / "moved")
        found = self.diagnosis()
        self.assertEqual(found.health, dev.BROKEN_OVERRIDE)
        self.assertIn("agent-suite uninstall --harness codex", found.remedy)
        self.assertNotIn("dev disable", found.remedy)

    def test_disabling_an_uninstalled_harness_is_refused(self):
        with it.session(self.paths, WRITER) as tx:
            tx.apply(ip.plan(self.paths, tx.manifest, ip.Request(uninstall=("codex",))), now=NOW)
        with self.assertRaises(dev.NotInstalled):
            self.disable()


# ---------------------------------------------------------------- stable upgrades


class StableUpgrade(Sandbox):
    def test_an_upgrade_leaves_the_override_intact(self):
        self.enable()
        codex_before = self.harness_world(".codex")
        self.activate(SHA_B)
        self.assertEqual(self.manifest().current, SHA_B)
        self.assertEqual(os.readlink(self.paths.active_link("codex")), str(self.checkout))
        self.assertEqual(self.manifest().harnesses["codex"], HarnessRecord("development", str(self.checkout)))
        self.assertEqual(self.harness_world(".codex"), codex_before)
        self.assertEqual({p.name for p in (self.home / ".claude/skills").iterdir()}, {"alpha", "gamma"})

    def test_an_upgrade_never_falls_back_from_a_broken_override(self):
        self.enable()
        os.rename(self.checkout, self.root / "moved")
        self.activate(SHA_B)
        self.assertEqual(self.manifest().harnesses["codex"].mode, "development")
        self.assertEqual(os.readlink(self.paths.active_link("codex")), str(self.checkout))
        self.assertEqual(self.diagnosis().health, dev.BROKEN_OVERRIDE)

    def test_disabling_after_an_upgrade_restores_the_latest_stable_membership(self):
        self.enable()
        self.activate(SHA_B)
        self.disable()
        self.assertEqual(self.codex_skills(), {"alpha", "gamma"})
        self.assertEqual(os.path.realpath(self.home / ".codex/skills/gamma"),
                         str(self.paths.version(SHA_B) / "skills/gamma"))


class RequestModes(Sandbox):
    def test_a_mode_change_needs_the_harness_planned(self):
        with self.assertRaises(ValueError):
            ip.plan(self.paths, self.manifest(), ip.Request(modes={"codex": HarnessRecord("stable")}))

    def test_a_development_mode_needs_a_normalized_absolute_source(self):
        for source in (None, "relative", "/a/../b"):
            with self.subTest(source=source), self.assertRaises(ValueError):
                ip.plan(self.paths, self.manifest(), ip.Request(
                    install=("codex",), modes={"codex": HarnessRecord("development", source)}))


if __name__ == "__main__":
    unittest.main()
