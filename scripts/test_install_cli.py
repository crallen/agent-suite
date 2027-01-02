#!/usr/bin/env python3
"""Tests for install_cli.py: the public commands against disposable homes.

    python3 scripts/test_install_cli.py
"""

from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import install_cli as install  # noqa: E402
import install_state  # noqa: E402
import install_transaction as it  # noqa: E402
from test_install_harnesses import SETTINGS_EXAMPLE, make_suite  # noqa: E402

SCRIPT = Path(__file__).resolve().parent / "install_cli.py"
SHA_A = "a" * 40
SHA_B = "b" * 40
WRITER = it.Writer(revision="c" * 40, tree_digest="sha256:" + "d" * 64)
OTHER_WRITER = it.Writer(revision="e" * 40, tree_digest="sha256:" + "f" * 64)
PRIVATE = "synthetic-private-value-0123"


class Crash(BaseException):
    pass


def snapshot(root: Path) -> dict[str, tuple]:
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
                found[str(path)] = ("file", path.read_bytes(), stat.S_IMODE(mode))
    return found


class Sandbox(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(os.path.realpath(scratch.name))
        self.home = self.root / "home"
        self.home.mkdir()
        self.environ = {"HOME": str(self.home)}
        self.paths = install_state.resolve_paths(self.environ)
        make_suite(self.paths.version(SHA_A))
        make_suite(self.paths.version(SHA_B), skills=("beta", "gamma"), codex=("beta",),
                   antigravity=("beta",), agents=("security-analyst",))
        self.settings = self.home / ".claude/settings.json"

    def cli(self, *argv: str, version: str | None = SHA_A, writer=WRITER) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        materialized = install.MaterializedVersion(version, "local") if version else None
        code = install.run(list(argv), environ=self.environ, version=materialized, writer=writer,
                           stdout=out, stderr=err)
        return code, out.getvalue(), err.getvalue()

    def cli_json(self, *argv: str, **kwargs) -> tuple[int, dict]:
        code, out, _ = self.cli(*argv, "--json", **kwargs)
        report = json.loads(out)
        self.assertEqual(report["exit_code"], code)
        return code, report

    def install_all(self, version: str = SHA_A) -> None:
        code, _, err = self.cli("install", version=version)
        self.assertEqual(code, 0, err)

    def without_storage(self, found: dict) -> dict:
        """Drop the lock and the storage directories a locked operation creates on first use."""
        storage = {self.paths.lock, self.paths.state, self.paths.active, self.paths.state_home,
                   self.home / ".local"}
        return {path: value for path, value in found.items() if Path(path) not in storage}

    def assertExit(self, expected: int, result: tuple) -> None:
        self.assertEqual(result[0], expected, result[1:])


class InstallTest(Sandbox):
    def test_fresh_install_links_every_harness_and_checks_healthy(self):
        self.install_all()
        self.assertEqual(os.readlink(self.home / ".codex/skills/alpha"),
                         str(self.paths.active_link("codex") / "platforms/codex/skills/alpha"))
        self.assertTrue((self.home / ".claude/skills/beta/SKILL.md").is_file())
        self.assertTrue((self.home / ".gemini/config/AGENTS.md").is_file())
        self.assertExit(0, self.cli("check"))

    def test_repeated_harness_options_install_only_those_harnesses(self):
        self.assertExit(0, self.cli("install", "--harness", "codex", "--harness", "antigravity"))
        self.assertFalse(os.path.lexists(self.home / ".claude"))
        manifest = install_state.read_manifest(self.paths)
        self.assertEqual(set(manifest.harnesses), {"codex", "antigravity"})

    def test_a_repeated_install_changes_nothing(self):
        self.install_all()
        before = snapshot(self.root)
        code, report = self.cli_json("install")
        self.assertEqual(code, 0)
        self.assertEqual(report["actions"], [])
        self.assertEqual(snapshot(self.root), before)

    def test_json_reports_harnesses_actions_and_revisions(self):
        code, report = self.cli_json("install", "--harness", "codex")
        self.assertEqual(code, 0)
        self.assertTrue(report["ok"])
        self.assertEqual(report["harnesses"], ["codex"])
        self.assertEqual(report["revision"], {"current_before": None, "current_after": SHA_A})
        kinds = {(a["kind"], a["path"]) for a in report["actions"]}
        self.assertIn(("create-link", str(self.home / ".codex/skills/alpha")), kinds)
        self.assertEqual(report["conflicts"], [])

    def test_a_new_version_reconciles_every_stable_harness(self):
        self.install_all()
        self.assertExit(0, self.cli("install", "--harness", "codex", version=SHA_B))
        self.assertFalse(os.path.lexists(self.home / ".claude/skills/alpha"))
        self.assertTrue((self.home / ".claude/skills/gamma/SKILL.md").is_file())
        self.assertEqual(install_state.read_manifest(self.paths).current, SHA_B)
        self.assertExit(0, self.cli("check"))

    def test_the_recorded_version_is_reused_when_none_is_offered(self):
        self.assertExit(0, self.cli("install", "--harness", "codex"))
        self.assertExit(0, self.cli("install", "--harness", "claude", version=None))
        self.assertTrue((self.home / ".claude/CLAUDE.md").is_file())

    def test_a_conflict_blocks_the_install_and_writes_nothing(self):
        (self.home / ".codex").mkdir()
        (self.home / ".codex/AGENTS.md").write_text(PRIVATE)
        before = snapshot(self.root)
        code, report = self.cli_json("install")
        self.assertEqual(code, 1)
        self.assertEqual([(c["kind"], c["path"]) for c in report["conflicts"]],
                         [("real-entry", str(self.home / ".codex/AGENTS.md"))])
        self.assertNotIn(PRIVATE, json.dumps(report))
        self.assertEqual(self.without_storage(snapshot(self.root)), self.without_storage(before))


class DefaultHarnessTest(Sandbox):
    def test_install_without_harness_options_keeps_to_the_installed_harnesses(self):
        self.assertExit(0, self.cli("install", "--harness", "codex"))
        code, report = self.cli_json("install", version=SHA_B)
        self.assertEqual(code, 0)
        self.assertEqual(report["harnesses"], ["codex"])
        self.assertEqual(set(install_state.read_manifest(self.paths).harnesses), {"codex"})
        self.assertFalse(os.path.lexists(self.home / ".claude"))
        self.assertFalse(os.path.lexists(self.home / ".gemini"))

    def test_a_fresh_install_without_harness_options_installs_all(self):
        self.install_all()
        self.assertEqual(set(install_state.read_manifest(self.paths).harnesses), {"claude", "codex", "antigravity"})

    def test_a_switch_of_current_is_reported(self):
        self.assertExit(0, self.cli("install", "--harness", "codex"))
        code, out, _ = self.cli("install", version=SHA_B)
        self.assertEqual(code, 0)
        self.assertIn(f"current {SHA_A} -> {SHA_B}", out)


class StorageFailureTest(Sandbox):
    def test_an_unwritable_lock_is_a_clean_exit_2(self):
        error = PermissionError(13, "Permission denied", str(self.paths.lock))
        with mock.patch.object(it, "operation_lock", side_effect=error):
            code, _, err = self.cli("install", "--harness", "codex")
        self.assertEqual(code, 2)
        self.assertIn("Permission denied", err)
        self.assertIn("nothing was changed", err)
        self.assertIsNone(install_state.read_manifest(self.paths))

    def test_a_journal_that_cannot_be_written_changes_nothing(self):
        with mock.patch.object(it, "atomic_write_json", side_effect=OSError(28, "No space left on device")):
            code, _, err = self.cli("install")
        self.assertEqual(code, 3)
        self.assertIn("No space left on device", err)
        self.assertFalse(self.settings.exists())  # the seed was removed again
        self.assertFalse(os.path.lexists(self.home / ".codex/skills"))
        with mock.patch.object(it, "atomic_write_json", side_effect=OSError(28, "No space left on device")):
            self.assertExit(2, self.cli("install", "--harness", "codex"))


class RecoverCommandTest(Sandbox):
    def test_recover_finishes_an_interrupted_transaction(self):
        def crash(stage: str) -> None:
            if stage == "apply:3:after":
                raise Crash(stage)
        with mock.patch.object(it, "_checkpoint", crash), self.assertRaises(Crash):
            self.cli("install", "--harness", "codex")
        code, _, err = self.cli("check")
        self.assertEqual(code, 1)
        self.assertIn("agent-suite recover", err)
        code, out, _ = self.cli("recover")
        self.assertEqual(code, 0)
        self.assertIn("rolled back", out)
        self.assertIsNone(it.pending_recovery(self.paths))
        self.assertIn("no unfinished transaction", self.cli("recover")[1])


class DryRunTest(Sandbox):
    def test_dry_run_reports_the_plan_and_writes_nothing_not_even_the_lock(self):
        before = snapshot(self.root)
        code, report = self.cli_json("install", "--dry-run")
        self.assertEqual(code, 0)
        self.assertTrue(report["dry_run"])
        self.assertIn(str(self.home / ".claude/agents/code-reviewer.md"), {a["path"] for a in report["actions"]})
        self.assertEqual(report["settings"][0]["state"], "absent")
        self.assertEqual(snapshot(self.root), before)

    def test_a_blocked_dry_run_exits_1(self):
        (self.home / ".gemini/config").mkdir(parents=True)
        (self.home / ".gemini/config/skills").symlink_to(self.root)
        code, report = self.cli_json("install", "--dry-run")
        self.assertEqual(code, 1)
        self.assertEqual(report["conflicts"][0]["kind"], "unknown-link")

    def test_uninstall_dry_run_keeps_everything(self):
        self.install_all()
        before = snapshot(self.root)
        code, report = self.cli_json("uninstall", "--harness", "codex", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("remove-link", {a["kind"] for a in report["actions"]})
        self.assertEqual(snapshot(self.root), before)


class CheckAndRepairTest(Sandbox):
    def test_check_reports_a_missing_link_and_repair_restores_it(self):
        self.install_all()
        os.unlink(self.home / ".codex/skills/alpha")
        code, report = self.cli_json("check")
        self.assertEqual(code, 1)
        self.assertFalse(report["health"]["codex"]["healthy"])
        self.assertTrue(report["health"]["claude"]["healthy"])
        self.assertIn(f"create-link: {self.home / '.codex/skills/alpha'}", report["health"]["codex"]["problems"])
        self.assertExit(0, self.cli("repair", "--harness", "codex"))
        self.assertExit(0, self.cli("check"))

    def test_check_reports_a_redirected_current_link(self):
        self.install_all()
        os.unlink(self.paths.current)
        self.paths.current.symlink_to(self.paths.version(SHA_B))
        code, report = self.cli_json("check", "--harness", "codex")
        self.assertEqual(code, 1)
        self.assertEqual(report["revision"]["actual"], SHA_B)
        self.assertEqual(report["revision"]["expected"], SHA_A)

    def test_check_of_an_uninstalled_harness_fails(self):
        self.assertExit(0, self.cli("install", "--harness", "codex"))
        self.assertExit(1, self.cli("check", "--harness", "claude"))

    def test_check_with_nothing_installed_fails(self):
        self.assertExit(1, self.cli("check"))

    def test_repair_refuses_a_harness_that_is_not_installed(self):
        self.assertExit(0, self.cli("install", "--harness", "codex"))
        self.assertExit(2, self.cli("repair", "--harness", "claude"))

    def test_repair_with_nothing_installed_is_a_usage_error(self):
        self.assertExit(2, self.cli("repair"))


class UninstallTest(Sandbox):
    def test_uninstall_removes_only_verified_codex_entries(self):
        (self.home / ".codex/skills/.system").mkdir(parents=True)
        (self.home / ".codex/skills/personal").mkdir()
        self.install_all()
        self.assertExit(0, self.cli("uninstall", "--harness", "codex"))
        self.assertFalse(os.path.lexists(self.home / ".codex/skills/alpha"))
        self.assertFalse(os.path.lexists(self.home / ".codex/AGENTS.md"))
        self.assertTrue((self.home / ".codex/skills/.system").is_dir())
        self.assertTrue((self.home / ".codex/skills/personal").is_dir())
        self.assertNotIn("codex", install_state.read_manifest(self.paths).harnesses)
        self.assertExit(0, self.cli("check"))
        self.assertTrue((self.home / ".claude/CLAUDE.md").is_file())

    def test_uninstall_keeps_the_claude_settings_file(self):
        self.install_all()
        self.assertExit(0, self.cli("uninstall", "--harness", "claude"))
        self.assertTrue(self.settings.is_file())
        self.assertFalse(os.path.lexists(self.home / ".claude/CLAUDE.md"))

    def test_uninstall_needs_an_explicit_harness(self):
        self.install_all()
        self.assertExit(2, self.cli("uninstall"))


class SettingsTest(Sandbox):
    def test_install_seeds_absent_settings_privately(self):
        code, report = self.cli_json("install", "--harness", "claude")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(self.settings.read_text()), SETTINGS_EXAMPLE)
        self.assertEqual(stat.S_IMODE(self.settings.stat().st_mode), 0o600)
        self.assertEqual([(s["seeded"], s["healthy"]) for s in report["settings"]], [(True, True)])

    def test_missing_rules_in_existing_settings_never_fail_install_but_fail_check(self):
        self.settings.parent.mkdir()
        personal = json.dumps({"theme": PRIVATE}).encode()
        self.settings.write_bytes(personal)
        code, out, err = self.cli("install", "--harness", "claude")
        self.assertEqual(code, 0, err)
        self.assertIn("add deny rule", out)
        self.assertNotIn(PRIVATE, out + err)
        self.assertEqual(self.settings.read_bytes(), personal)

        code, report = self.cli_json("check")
        self.assertEqual(code, 1)
        self.assertFalse(report["health"]["claude"]["healthy"])
        self.assertFalse(report["settings"][0]["healthy"])
        self.assertNotIn(PRIVATE, json.dumps(report))

    def test_repair_seeds_settings_that_were_removed(self):
        self.install_all()
        self.settings.unlink()
        self.assertExit(1, self.cli("check"))
        self.assertExit(0, self.cli("repair"))
        self.assertEqual(json.loads(self.settings.read_text()), SETTINGS_EXAMPLE)

    def test_a_seed_that_fails_verification_is_removed_and_the_install_restored(self):
        def loosen(stage: str) -> None:
            if stage == "apply:0:after" and self.settings.exists():
                self.settings.chmod(0o644)

        before = snapshot(self.root)
        with mock.patch.object(it, "_checkpoint", loosen):
            code, _, err = self.cli("install", "--harness", "claude")
        self.assertEqual(code, 3, err)
        self.assertIn("seeded settings", err)
        self.assertEqual(self.without_storage(snapshot(self.root)), self.without_storage(before))
        self.assertIsNone(install_state.read_manifest(self.paths))


class RecoveryTest(Sandbox):
    def crash_install(self) -> None:
        def crash(stage: str) -> None:
            if stage == "apply:3:after":
                raise Crash(stage)
        with mock.patch.object(it, "_checkpoint", crash), self.assertRaises(Crash):
            self.cli("install", "--harness", "codex")

    def test_status_and_check_report_pending_recovery_without_the_lock(self):
        self.crash_install()
        with install_state.operation_lock(self.paths):
            code, status = self.cli_json("status")
            self.assertEqual(code, 0)
            self.assertEqual(status["pending_recovery"]["phase"], "applying")
            self.assertEqual(status["pending_recovery"]["writer"], WRITER.to_json())
            code, check = self.cli_json("check", "--harness", "codex")
            self.assertEqual(code, 1)
            self.assertIsNotNone(check["pending_recovery"])

    def test_the_next_install_recovers_and_completes(self):
        self.crash_install()
        self.assertExit(0, self.cli("install", "--harness", "codex"))
        self.assertIsNone(it.pending_recovery(self.paths))
        self.assertExit(0, self.cli("check"))

    def test_repair_recovers_an_interrupted_first_install_before_finding_nothing_installed(self):
        self.crash_install()
        code, _, err = self.cli("repair")
        self.assertEqual(code, 2)
        self.assertIn("no harness is installed", err)
        self.assertIsNone(it.pending_recovery(self.paths))
        self.assertFalse(os.path.lexists(self.home / ".codex/skills"))

    def test_install_without_a_version_recovers_an_interrupted_first_install_before_refusing(self):
        self.crash_install()
        code, _, err = self.cli("install", version=None)
        self.assertEqual(code, 2)
        self.assertIn("no suite version is installed", err)
        self.assertIsNone(it.pending_recovery(self.paths))

    def test_a_journal_from_another_installer_needs_manual_recovery(self):
        self.crash_install()
        code, _, err = self.cli("install", "--harness", "codex", writer=OTHER_WRITER)
        self.assertEqual(code, 4)
        self.assertIn("journal is preserved", err)
        self.assertTrue(self.paths.journal.exists())

    def test_an_unreadable_journal_needs_manual_recovery_even_for_status(self):
        self.paths.state.mkdir(parents=True)
        self.paths.journal.write_text("{")
        self.assertExit(4, self.cli("status"))

    def test_a_held_lock_refuses_a_mutation(self):
        with install_state.operation_lock(self.paths):
            self.assertExit(2, self.cli("install"))


class StatusTest(Sandbox):
    def test_status_reports_modes_revisions_and_health(self):
        self.assertExit(0, self.cli("install", "--harness", "codex"))
        code, report = self.cli_json("status", writer=None)
        self.assertEqual(code, 0)
        self.assertEqual(report["revision"], {"installer": None, "expected": SHA_A, "actual": SHA_A,
                                              "retained_versions": 1})
        self.assertEqual(report["health"]["codex"]["mode"], "stable")
        self.assertTrue(report["health"]["codex"]["healthy"])
        self.assertEqual(report["health"]["claude"], {"mode": "uninstalled", "revision": None, "source": None,
                                                      "healthy": None, "problems": []})
        self.assertIsNone(report["pending_recovery"])

    def test_status_text_names_each_harness(self):
        self.install_all()
        code, out, _ = self.cli("status")
        self.assertEqual(code, 0)
        self.assertIn(f"codex: stable {SHA_A} healthy", out)


class UsageTest(Sandbox):
    def test_unsupported_commands_and_options_are_usage_errors(self):
        for argv in (["update"], ["rollback"], ["install", "--revision", SHA_A],
                     ["install", "--lock-file", "x"], ["install", "--dotfiles-root", "x"],
                     ["install", "--harness", "vim"], ["check", "--dry-run"], []):
            with self.subTest(argv=argv):
                self.assertExit(2, self.cli(*argv))

    def test_usage_errors_are_json_when_asked(self):
        code, report = self.cli_json("update")
        self.assertEqual(code, 2)
        self.assertTrue(report["errors"])

    def test_a_mutation_without_an_installer_identity_is_refused(self):
        self.assertExit(2, self.cli("install", writer=None))
        self.assertIsNone(install_state.read_manifest(self.paths))

    def test_install_without_a_materialized_version_is_refused(self):
        self.assertExit(2, self.cli("install", version=None))

    def test_a_malformed_manifest_stops_every_command(self):
        self.paths.state.mkdir(parents=True)
        self.paths.manifest.write_text("[]")
        for command in ("install", "check", "status", "repair"):
            with self.subTest(command=command):
                self.assertExit(2, self.cli(command))

    def test_a_relative_home_is_a_configuration_error(self):
        self.environ = {"HOME": "relative"}
        self.assertExit(2, self.cli("status"))

    def test_the_script_runs_standalone_and_refuses_install_without_a_version(self):
        environ = {"PATH": os.environ.get("PATH", ""), "HOME": str(self.root / "empty-home")}
        result = subprocess.run([sys.executable, str(SCRIPT), "install", "--json"], env=environ,
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("no suite version is installed", json.loads(result.stdout)["errors"][0])
        self.assertFalse((self.root / "empty-home").exists())


if __name__ == "__main__":
    unittest.main()
