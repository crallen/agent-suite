#!/usr/bin/env python3
"""Tests for install_cli.py: the public commands against disposable homes.

    python3 scripts/test_install_cli.py
"""

from __future__ import annotations

import io
import dataclasses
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

import install_bootstrap as ib  # noqa: E402
import install_cli as install  # noqa: E402
import install_lock  # noqa: E402
import install_state  # noqa: E402
import install_transaction as it  # noqa: E402
import install_versions as iv  # noqa: E402
from test_install_dev import GIT_ENVIRONMENT, make_checkout  # noqa: E402
from test_install_harnesses import SETTINGS_EXAMPLE, make_suite, write  # noqa: E402

SCRIPT = Path(__file__).resolve().parent / "install_cli.py"
SHA_A = "a1" * 20
SHA_B = "b2" * 20
SHA_UNKNOWN = "9" * 40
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

    def cli(self, *argv: str, version: str | None = SHA_A, writer=WRITER,
            services: install.Services | None = None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        materialized = None
        if version:
            materialized = install.MaterializedVersion(version, "local", ib.tree_digest(self.paths.version(version)))
        code = install.run(list(argv), environ=self.environ, version=materialized, writer=writer,
                           stdout=out, stderr=err, services=services or self.offline())
        return code, out.getvalue(), err.getvalue()

    def offline(self) -> install.Services:
        """Services that fail the test if a command reaches for the network or another installer."""
        def unexpected(*args, **kwargs):
            raise AssertionError("this command must not reach upstream or run another installer")
        return install.Services(revision_store=unexpected, run_installer=unexpected)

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
        self.assertEqual(report["revision"], {"installer": None, "cli": None, "expected": SHA_A, "actual": SHA_A,
                                              "pinned": None, "development": {}, "retained_versions": 1})
        self.assertEqual(report["issues"], [])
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
        for argv in (["install", "--dotfiles-root", "x"], ["install", "--harness", "vim"], ["check", "--dry-run"],
                     ["update", "--harness", "codex"], ["rollback", "--revision", "main"], ["dev"],
                     ["dev", "enable", "codex"], ["dev", "enable", "vim", "--source", "/x"], ["versions", "--dry-run"],
                     ["install", "--lock-file", "missing.lock"], []):
            with self.subTest(argv=argv):
                self.assertExit(2, self.cli(*argv))

    def test_usage_errors_are_json_when_asked(self):
        code, report = self.cli_json("update", "--harness", "codex")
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


# ---------------------------------------------------------------- versions, pins and overrides


class FakeStore:
    """The revision store at its network boundary: upstream's default branch and what is on it.

    Versions it hands out are the sandbox's version directories, as a real
    retrieval leaves them after materializing.
    """

    def __init__(self, paths: install_state.Paths, tip: str, on_branch=()) -> None:
        self.paths = paths
        self.tip = tip
        self.on_branch = {tip, *on_branch}
        self.refreshes = 0
        self.retrieved: list[str] = []

    def refresh(self) -> iv.Upstream:
        self.refreshes += 1
        return iv.Upstream("file:///upstream.git", self.tip)

    def retrieve(self, revision: str, *, expected: str | None = None, upstream=None) -> iv.Version:
        self.retrieved.append(revision)
        if expected is not None and revision != expected:
            raise iv.RevisionRejected(f"{revision} is not {expected}")
        path = self.paths.version(revision)
        if not path.is_dir():
            raise iv.RevisionUnavailable(f"no commit {revision}")
        if revision not in self.on_branch:
            raise iv.RevisionRejected(f"commit {revision} is not on the default branch")
        return iv.Version(revision, "upstream", path, ib.tree_digest(path))


class Versions(Sandbox):
    def setUp(self) -> None:
        super().setUp()
        self.lock = self.root / "agent-suite.lock"
        self.handoffs: list[tuple] = []

    def pin(self, sha: str) -> None:
        self.lock.write_text(install_lock.Pin(sha).to_text())

    def pinned(self) -> str:
        return install_lock.read_pin(self.lock).revision

    def services(self, store: FakeStore | None = None, runner=None) -> install.Services:
        def no_store(paths):
            raise AssertionError("this command must not reach upstream")

        def no_runner(*args, **kwargs):
            raise AssertionError("this command must not run another installer")
        return install.Services(revision_store=(lambda paths: store) if store else no_store,
                                run_installer=runner or no_runner)

    def candidate_runner(self, exit_code: int | None = None):
        """Stand in for the handed-over installer: this same CLI, run as that version."""
        def run(root: Path, argv, environ, *, handoff=None):
            self.handoffs.append((root, list(argv), handoff))
            if exit_code is not None:
                return exit_code
            writer = it.Writer(root.name, ib.tree_digest(root))
            return self.cli(*argv, version=handoff, writer=writer)[0]
        return run

    def give_installer(self, sha: str, min_schema: int = 1, max_schema: int = 2) -> None:
        """Make a synthetic version carry an installer's static files."""
        root = self.paths.version(sha)
        write(root / "install-meta.json", json.dumps({"min_state_schema": min_schema, "max_state_schema": max_schema}))
        write(root / "scripts/agent-suite", "#!/usr/bin/env python3\n# agent-suite launcher\n")

    def manifest(self) -> install_state.Manifest:
        return install_state.read_manifest(self.paths)

    def update_to(self, sha: str, **kwargs) -> tuple[int, str, str]:
        store = FakeStore(self.paths, sha, **kwargs)
        return self.cli("update", "--lock-file", str(self.lock), version=None, services=self.services(store))


class UpdateTest(Versions):
    def test_update_activates_the_upstream_tip_and_then_moves_the_pin(self):
        self.install_all()
        self.pin(SHA_A)
        store = FakeStore(self.paths, SHA_B)
        code, report = self.cli_json("update", "--lock-file", str(self.lock), version=None,
                                     services=self.services(store))
        self.assertEqual(code, 0, report["errors"])
        self.assertEqual(store.refreshes, 1)
        self.assertEqual(self.manifest().current, SHA_B)
        self.assertEqual(self.manifest().versions[SHA_B].provenance, "upstream")
        self.assertEqual(self.pinned(), SHA_B)
        self.assertEqual(report["revision"]["candidate"], SHA_B)
        self.assertEqual(report["pin"], {"path": str(self.lock), "revision": SHA_B, "changes": True})
        self.assertTrue((self.home / ".claude/skills/gamma/SKILL.md").is_file())
        self.assertExit(0, self.cli("check", "--lock-file", str(self.lock)))

    def test_a_healthy_unchanged_installation_is_a_no_op(self):
        self.install_all()
        self.pin(SHA_A)
        before = snapshot(self.root)
        code, out, _ = self.update_to(SHA_A)
        self.assertEqual(code, 0)
        self.assertIn("up to date", out)
        self.assertEqual(snapshot(self.root), before)

    def test_an_up_to_date_installation_with_drift_is_reported_not_healthy(self):
        self.install_all()
        self.pin(SHA_A)
        (self.home / ".codex/AGENTS.md").unlink()
        before = snapshot(self.root)
        code, out, err = self.update_to(SHA_A)
        self.assertEqual(code, 1, err)
        self.assertNotIn("healthy", out)
        self.assertIn("agent-suite repair", out + err)
        self.assertEqual(snapshot(self.root), before)

    def test_an_up_to_date_version_whose_recorded_digest_differs_is_reported(self):
        self.install_all()
        self.pin(SHA_A)
        manifest = self.manifest()
        install_state.write_manifest(self.paths, dataclasses.replace(
            manifest, versions={SHA_A: install_state.VersionRecord("upstream", "sha256:" + "0" * 64)}))
        code, out, err = self.update_to(SHA_A)
        self.assertEqual(code, 1, err)
        self.assertNotIn("healthy", out)
        self.assertIn("recorded digest", out + err)

    def test_a_dry_run_compares_pinned_installed_and_candidate_and_writes_nothing(self):
        self.install_all()
        self.pin(SHA_A)
        self.give_installer(SHA_B)
        before = snapshot(self.root)
        code, report = self.cli_json("update", "--dry-run", "--lock-file", str(self.lock), version=None,
                                     services=self.services(FakeStore(self.paths, SHA_B)))
        self.assertEqual(code, 0)
        self.assertEqual({k: report["revision"][k] for k in ("pinned", "installed", "candidate")},
                         {"pinned": SHA_A, "installed": SHA_A, "candidate": SHA_B})
        self.assertIn(("create-link", str(self.home / ".claude/skills/gamma")),
                      {(a["kind"], a["path"]) for a in report["actions"]})
        self.assertEqual(report["pin"]["changes"], True)
        self.assertEqual(snapshot(self.root), before)  # and no installer ran: the runner would fail

    def test_a_failed_pin_write_rolls_back_the_activation(self):
        self.install_all()
        self.pin(SHA_A)
        with mock.patch.object(install_lock.PinRecord, "apply", side_effect=OSError(28, "No space left")):
            code, _, err = self.update_to(SHA_B)
        self.assertEqual(code, 3, err)
        self.assertEqual(self.manifest().current, SHA_A)
        self.assertEqual(os.readlink(self.paths.current), str(self.paths.version(SHA_A)))
        self.assertEqual(self.pinned(), SHA_A)
        self.assertIsNone(it.pending_recovery(self.paths))
        self.assertExit(0, self.cli("check"))

    def test_update_never_stages_the_lock_file(self):
        repository = self.root / "dotfiles"
        repository.mkdir()
        subprocess.run(["git", "init", "--quiet", str(repository)], check=True, env={**os.environ, **GIT_ENVIRONMENT})
        self.lock = repository / "agent-suite.lock"
        self.install_all()
        self.pin(SHA_A)
        self.assertExit(0, self.update_to(SHA_B))
        status = subprocess.run(["git", "-C", str(repository), "status", "--porcelain"], capture_output=True,
                                text=True, check=True, env={**os.environ, **GIT_ENVIRONMENT}).stdout
        self.assertEqual(status, "?? agent-suite.lock\n")

    def test_the_candidate_installer_runs_the_transaction_and_then_becomes_the_cli(self):
        self.install_all()
        ib.point_cli(self.paths, SHA_A)
        self.pin(SHA_A)
        self.give_installer(SHA_B)
        runner = self.candidate_runner()
        code, _, err = self.cli("update", "--lock-file", str(self.lock), version=None,
                                services=self.services(FakeStore(self.paths, SHA_B), runner))
        self.assertEqual(code, 0, err)
        self.assertEqual(self.handoffs, [(self.paths.version(SHA_B), ["update", "--lock-file", str(self.lock)],
                                          SHA_B)])
        self.assertEqual(self.manifest().current, SHA_B)
        self.assertEqual(self.pinned(), SHA_B)
        self.assertEqual(os.readlink(self.paths.cli), str(self.paths.version(SHA_B)))
        self.assertTrue(self.paths.launcher.is_file())
        self.assertIn("now runs the installer", err)

    def test_a_prune_while_a_candidate_is_handed_over_keeps_the_candidate(self):
        self.install_all()
        ib.point_cli(self.paths, SHA_A)
        self.give_installer(SHA_B)
        candidate = self.candidate_runner()

        def runner(root, argv, environ, *, handoff=None):
            self.assertExit(0, self.cli("prune", version=None))  # another process, before the child locks
            return candidate(root, argv, environ, handoff=handoff)

        code, _, err = self.cli("update", version=None,
                                services=self.services(FakeStore(self.paths, SHA_B), runner))
        self.assertEqual(code, 0, err)
        self.assertEqual(self.manifest().current, SHA_B)
        self.assertIsNone(self.manifest().promotion)

    def test_after_rolling_back_the_next_update_never_demotes_the_cli(self):
        self.give_installer(SHA_A)
        self.give_installer(SHA_B)
        self.install_all()
        ib.point_cli(self.paths, SHA_A)
        self.assertExit(0, self.cli("update", version=None,
                                    services=self.services(FakeStore(self.paths, SHA_B), self.candidate_runner())))
        self.assertEqual(os.readlink(self.paths.cli), str(self.paths.version(SHA_B)))
        self.assertExit(0, self.cli("rollback", version=None))
        self.assertEqual(self.manifest().current, SHA_A)

        code, out, err = self.cli("update", version=None, services=self.services(FakeStore(self.paths, SHA_A)))
        self.assertEqual(code, 0, err)
        self.assertIn("up to date", out)
        self.assertEqual(os.readlink(self.paths.cli), str(self.paths.version(SHA_B)))

    def test_a_failed_candidate_keeps_the_previous_cli(self):
        self.install_all()
        ib.point_cli(self.paths, SHA_A)
        self.pin(SHA_A)
        self.give_installer(SHA_B)
        code, _, _ = self.cli("update", "--lock-file", str(self.lock), version=None,
                              services=self.services(FakeStore(self.paths, SHA_B), self.candidate_runner(3)))
        self.assertEqual(code, 3)
        self.assertEqual(os.readlink(self.paths.cli), str(self.paths.version(SHA_A)))
        self.assertEqual(self.manifest().current, SHA_A)
        self.assertEqual(self.pinned(), SHA_A)

    def test_the_cli_is_not_promoted_while_a_rollback_target_fails_to_verify(self):
        self.install_all()
        ib.point_cli(self.paths, SHA_A)
        self.give_installer(SHA_B)
        write(self.paths.version(SHA_A) / "skills/alpha/SKILL.md", "changed after installation\n")
        code, _, err = self.cli("update", version=None,
                                services=self.services(FakeStore(self.paths, SHA_B), self.candidate_runner()))
        self.assertEqual(code, 0, err)
        self.assertEqual(self.manifest().current, SHA_B)
        self.assertEqual(os.readlink(self.paths.cli), str(self.paths.version(SHA_A)))
        self.assertIn(f"rollback target {SHA_A} does not verify", err)

    def test_the_cli_is_not_promoted_while_a_rollback_target_cannot_be_planned(self):
        self.install_all()
        ib.point_cli(self.paths, SHA_A)
        self.give_installer(SHA_B)
        (self.paths.version(SHA_A) / "skills/broken").mkdir()  # a skill without SKILL.md: no inventory
        manifest = self.manifest()
        record = install_state.VersionRecord("upstream", ib.tree_digest(self.paths.version(SHA_A)))
        install_state.write_manifest(self.paths, dataclasses.replace(
            manifest, versions={**manifest.versions, SHA_A: record}))
        code, _, err = self.cli("update", version=None,
                                services=self.services(FakeStore(self.paths, SHA_B), self.candidate_runner()))
        self.assertEqual(code, 0, err)
        self.assertEqual(self.manifest().current, SHA_B)
        self.assertEqual(os.readlink(self.paths.cli), str(self.paths.version(SHA_A)))
        self.assertIn(f"rollback target {SHA_A} cannot be activated", err)

    def test_a_candidate_that_cannot_read_the_state_has_only_its_content_activated(self):
        self.install_all()
        ib.point_cli(self.paths, SHA_A)
        self.give_installer(SHA_B, min_schema=3, max_schema=3)
        code, out, err = self.cli("update", version=None, services=self.services(FakeStore(self.paths, SHA_B)))
        self.assertEqual(code, 0, err)
        self.assertEqual(self.manifest().current, SHA_B)
        self.assertEqual(os.readlink(self.paths.cli), str(self.paths.version(SHA_A)))
        self.assertIn("installed CLI activates its content", out)

    def test_update_keeps_development_overrides(self):
        with mock.patch.dict(os.environ, GIT_ENVIRONMENT):
            self.install_all()
            checkout = make_checkout(self.root / "checkout", skills=("alpha", "dev-only"), codex=("dev-only",))
            self.assertExit(0, self.cli("dev", "enable", "codex", "--source", str(checkout)))
            code, report = self.cli_json("update", version=None, services=self.services(FakeStore(self.paths, SHA_B)))
        self.assertEqual(code, 0, report["errors"])
        self.assertEqual(report["revision"]["development"], {"codex": str(checkout)})
        self.assertEqual(self.manifest().harnesses["codex"].source, str(checkout))
        self.assertEqual(os.readlink(self.paths.active_link("codex")), str(checkout))
        self.assertTrue(os.path.lexists(self.home / ".codex/skills/dev-only"))


class RollbackCommandTest(Versions):
    def setUp(self) -> None:
        super().setUp()
        self.install_all()  # SHA_A, local provenance
        self.pin(SHA_A)
        with mock.patch.object(install, "_trust", return_value="upstream"):  # pinning A was vetted earlier
            self.assertExit(0, self.update_to(SHA_B))

    def test_rollback_returns_offline_to_the_previous_activation(self):
        code, report = self.cli_json("rollback", version=None)
        self.assertEqual(code, 0, report["errors"])
        self.assertEqual(self.manifest().current, SHA_A)
        self.assertFalse(os.path.lexists(self.home / ".claude/skills/gamma"))
        self.assertEqual(self.pinned(), SHA_B)  # no --lock-file, no pin change

    def test_rollback_with_a_lock_file_restores_the_pin_in_the_same_transaction(self):
        store = FakeStore(self.paths, SHA_B, on_branch=[SHA_A])  # A passes the ancestry check
        code, _, err = self.cli("rollback", "--lock-file", str(self.lock), version=None,
                                services=self.services(store))
        self.assertEqual(code, 0, err)
        self.assertEqual((self.manifest().current, self.pinned()), (SHA_A, SHA_A))
        self.assertEqual(self.manifest().versions[SHA_A].provenance, "upstream")

    def test_a_recorded_upstream_version_is_rechecked_before_it_is_pinned(self):
        manifest = self.manifest()
        install_state.write_manifest(self.paths, dataclasses.replace(manifest, versions={
            **manifest.versions, SHA_A: install_state.VersionRecord("upstream", manifest.versions[SHA_A].digest)}))
        code, _, err = self.cli("rollback", "--lock-file", str(self.lock), version=None,
                                services=self.services(FakeStore(self.paths, SHA_B)))  # A is not on the branch
        self.assertEqual(code, 1, err)
        self.assertIn("not on the default branch", err)
        self.assertEqual((self.manifest().current, self.pinned()), (SHA_B, SHA_B))

    def test_offline_a_recorded_upstream_version_is_pinned_on_its_record(self):
        manifest = self.manifest()
        install_state.write_manifest(self.paths, dataclasses.replace(manifest, versions={
            **manifest.versions, SHA_A: install_state.VersionRecord("upstream", manifest.versions[SHA_A].digest)}))

        class Offline(FakeStore):
            def retrieve(self, revision, **kwargs):
                raise iv.RevisionUnavailable("cannot fetch the default branch")

        code, out, err = self.cli("rollback", "--lock-file", str(self.lock), version=None,
                                  services=self.services(Offline(self.paths, SHA_B)))
        self.assertEqual(code, 0, err)
        self.assertEqual((self.manifest().current, self.pinned()), (SHA_A, SHA_A))
        self.assertIn("recorded upstream provenance", out + err)

    def test_a_local_version_off_the_default_branch_is_never_pinned(self):
        code, _, err = self.cli("rollback", "--lock-file", str(self.lock), version=None,
                                services=self.services(FakeStore(self.paths, SHA_B)))
        self.assertEqual(code, 1, err)
        self.assertIn("ancestry check", err)
        self.assertEqual((self.manifest().current, self.pinned()), (SHA_B, SHA_B))

    def test_a_failed_pin_write_restores_the_previous_version(self):
        store = FakeStore(self.paths, SHA_B, on_branch=[SHA_A])
        with mock.patch.object(install_lock.PinRecord, "apply", side_effect=OSError(5, "I/O error")):
            code, _, _ = self.cli("rollback", "--lock-file", str(self.lock), version=None,
                                  services=self.services(store))
        self.assertEqual(code, 3)
        self.assertEqual((self.manifest().current, self.pinned()), (SHA_B, SHA_B))

    def test_rollback_dry_run_reports_the_plan_and_writes_nothing(self):
        before = snapshot(self.root)
        code, report = self.cli_json("rollback", "--dry-run", "--revision", SHA_A, version=None)
        self.assertEqual(code, 0)
        self.assertEqual(report["revision"]["target"], SHA_A)
        self.assertIn(("remove-link", str(self.home / ".claude/skills/gamma")),
                      {(a["kind"], a["path"]) for a in report["actions"]})
        self.assertEqual(snapshot(self.root), before)

    def test_an_unretained_revision_is_refused(self):
        self.assertExit(1, self.cli("rollback", "--revision", SHA_UNKNOWN, version=None))
        self.assertEqual(self.manifest().current, SHA_B)


class InstallExactTest(Versions):
    def test_install_from_the_pin_uses_a_retained_upstream_version_offline(self):
        self.install_all()
        self.pin(SHA_A)
        self.assertExit(0, self.update_to(SHA_B))
        self.assertExit(0, self.cli("rollback", version=None))
        code, _, err = self.cli("install", "--lock-file", str(self.lock), version=None)
        self.assertEqual(code, 0, err)
        self.assertEqual((self.manifest().current, self.pinned()), (SHA_B, SHA_B))

    def test_install_never_moves_the_pin(self):
        self.install_all()
        self.pin(SHA_A)
        code, _, err = self.cli("install", "--revision", SHA_B, "--lock-file", str(self.lock), version=None,
                                services=self.services(FakeStore(self.paths, SHA_B)))
        self.assertEqual(code, 2)
        self.assertIn("never moves the pin", err)
        self.assertEqual((self.manifest().current, self.pinned()), (SHA_A, SHA_A))

    def test_a_local_pinned_version_must_pass_the_ancestry_check(self):
        self.install_all()  # SHA_A with local provenance
        self.pin(SHA_A)
        refused = self.cli("install", "--lock-file", str(self.lock), version=None,
                           services=self.services(FakeStore(self.paths, SHA_B)))
        self.assertExit(1, refused)
        self.assertEqual(self.manifest().versions[SHA_A].provenance, "local")
        accepted = self.cli("install", "--lock-file", str(self.lock), version=None,
                            services=self.services(FakeStore(self.paths, SHA_B, on_branch=[SHA_A])))
        self.assertExit(0, accepted)
        self.assertEqual(self.manifest().versions[SHA_A].provenance, "upstream")

    def test_a_handed_over_version_must_be_the_pinned_one(self):
        self.pin(SHA_B)
        self.assertExit(2, self.cli("install", "--lock-file", str(self.lock), version=SHA_A))
        self.assertIsNone(install_state.read_manifest(self.paths))

    def test_a_pinned_installer_that_supports_the_state_installs_itself(self):
        self.install_all()
        ib.point_cli(self.paths, SHA_A)
        self.give_installer(SHA_B)
        self.pin(SHA_B)
        store = FakeStore(self.paths, SHA_B)
        code, _, err = self.cli("install", "--harness", "codex", "--lock-file", str(self.lock), version=None,
                                services=self.services(store, self.candidate_runner()))
        self.assertEqual(code, 0, err)
        self.assertEqual(store.retrieved, [SHA_B])
        self.assertEqual(self.handoffs, [(self.paths.version(SHA_B), ["install", "--harness=codex"], SHA_B)])
        self.assertEqual((self.manifest().current, self.pinned()), (SHA_B, SHA_B))
        self.assertEqual(os.readlink(self.paths.cli), str(self.paths.version(SHA_B)))

    def test_a_dry_run_of_a_pinned_install_never_runs_its_installer(self):
        self.install_all()
        self.give_installer(SHA_B)
        self.pin(SHA_B)
        before = snapshot(self.root)
        code, report = self.cli_json("install", "--dry-run", "--lock-file", str(self.lock), version=None,
                                     services=self.services(FakeStore(self.paths, SHA_B)))
        self.assertEqual(code, 0, report["errors"])
        self.assertEqual(report["revision"]["current_after"], SHA_B)
        self.assertEqual(snapshot(self.root), before)


class VersionsCommandTest(Versions):
    SHAS = ("c1" * 20, "c2" * 20, "c3" * 20)

    def setUp(self) -> None:
        super().setUp()
        for sha in self.SHAS:
            make_suite(self.paths.version(sha))
        for sha in (SHA_A, *self.SHAS):
            self.assertExit(0, self.cli("install", version=sha))

    def test_versions_reports_each_version_with_its_protection_offline(self):
        self.pin(self.SHAS[2])
        code, report = self.cli_json("versions", "--lock-file", str(self.lock), version=None)
        self.assertEqual(code, 0)
        listed = {v["revision"]: v for v in report["versions"]}
        self.assertEqual(listed[self.SHAS[2]]["marks"], ["current", "pinned"])
        self.assertEqual(listed[self.SHAS[1]]["reasons"], ["recent activation"])
        self.assertEqual(listed[SHA_A]["action"], "remove")
        self.assertEqual(listed[SHA_A]["provenance"], "local")
        self.assertEqual((listed[SHA_B]["action"], listed[SHA_B]["recorded"]), ("skip", False))  # never installed
        self.assertEqual(listed[self.SHAS[2]]["reasons"][:2], ["current", "current link"])
        self.assertEqual(len(set(listed[self.SHAS[2]]["reasons"])), len(listed[self.SHAS[2]]["reasons"]))
        self.assertEqual(report["revision"]["installed"], self.SHAS[2])

    def test_prune_dry_run_previews_and_prune_removes_only_unused_versions(self):
        before = snapshot(self.root)
        code, report = self.cli_json("prune", "--dry-run", version=None)
        self.assertEqual(code, 0)
        self.assertEqual({v["revision"] for v in report["versions"] if v["action"] == "remove"}, {SHA_A})
        self.assertEqual(snapshot(self.root), before)
        self.assertExit(0, self.cli("prune", version=None))
        self.assertFalse(self.paths.version(SHA_A).exists())
        self.assertNotIn(SHA_A, self.manifest().versions)
        self.assertTrue(all(self.paths.version(sha).is_dir() for sha in self.SHAS))

    def test_prune_and_versions_with_the_lock_file_protect_the_pinned_version(self):
        self.pin(SHA_A)
        code, report = self.cli_json("versions", "--lock-file", str(self.lock), version=None)
        listed = {v["revision"]: v for v in report["versions"]}
        self.assertEqual((listed[SHA_A]["action"], listed[SHA_A]["reasons"]), ("keep", ["pinned"]))
        code, report = self.cli_json("prune", "--dry-run", "--lock-file", str(self.lock), version=None)
        self.assertEqual([v["revision"] for v in report["versions"] if v["action"] == "remove"], [])
        self.assertExit(0, self.cli("prune", "--lock-file", str(self.lock), version=None))
        self.assertTrue(self.paths.version(SHA_A).is_dir())
        self.assertIn(SHA_A, self.manifest().versions)


class DevCommandTest(Versions):
    def setUp(self) -> None:
        super().setUp()
        patcher = mock.patch.dict(os.environ, GIT_ENVIRONMENT)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.install_all()
        self.pin(SHA_A)
        self.checkout = make_checkout(self.root / "checkout", skills=("alpha", "dev-only"), codex=("dev-only",))

    def test_enable_and_disable_switch_one_harness_and_never_touch_the_pin(self):
        pin = self.lock.read_bytes()
        self.assertExit(0, self.cli("dev", "enable", "codex", "--source", str(self.checkout), version=None))
        self.assertEqual(self.manifest().harnesses["codex"].mode, "development")
        self.assertTrue(os.path.lexists(self.home / ".codex/skills/dev-only"))
        self.assertEqual(os.readlink(self.paths.active_link("claude")), str(self.paths.current))
        self.assertExit(0, self.cli("dev", "disable", "codex", version=None))
        self.assertEqual(self.manifest().harnesses["codex"].mode, "stable")
        self.assertFalse(os.path.lexists(self.home / ".codex/skills/dev-only"))
        self.assertEqual(self.lock.read_bytes(), pin)

    def test_enabling_an_uninstalled_claude_seeds_and_verifies_its_settings(self):
        self.assertExit(0, self.cli("uninstall", "--harness", "claude", version=None))
        settings = self.home / ".claude/settings.json"
        settings.unlink()
        code, report = self.cli_json("dev", "enable", "claude", "--source", str(self.checkout), version=None)
        self.assertEqual(code, 0, report)
        self.assertEqual(stat.S_IMODE(settings.stat().st_mode), 0o600)
        self.assertEqual([(s["harness"], s["seeded"]) for s in report["settings"]], [("claude", True)])
        self.assertExit(0, self.cli("check", "--harness", "claude", version=None))
        settings.unlink()
        self.assertExit(0, self.cli("dev", "disable", "claude", version=None))
        self.assertTrue(settings.exists())

    def test_enable_dry_run_writes_nothing(self):
        before = snapshot(self.home)
        code, report = self.cli_json("dev", "enable", "codex", "--source", str(self.checkout), "--dry-run",
                                     version=None)
        self.assertEqual(code, 0)
        self.assertIn(("set-activation", str(self.paths.active_link("codex"))),
                      {(a["kind"], a["path"]) for a in report["actions"]})
        self.assertEqual(snapshot(self.home), before)

    def test_an_invalid_source_is_refused(self):
        self.assertExit(2, self.cli("dev", "enable", "codex", "--source", str(self.root), version=None))

    def test_dev_status_reports_pinned_stable_and_development_identities(self):
        self.assertExit(0, self.cli("dev", "enable", "codex", "--source", str(self.checkout), version=None))
        (self.checkout / "scratch.txt").write_text("uncommitted\n")
        code, report = self.cli_json("dev", "status", "--lock-file", str(self.lock), version=None)
        self.assertEqual(code, 0)
        self.assertEqual({k: report["revision"][k] for k in ("installed", "pinned", "development")},
                         {"installed": SHA_A, "pinned": SHA_A, "development": {"codex": str(self.checkout)}})
        codex = report["health"]["codex"]
        self.assertEqual((codex["mode"], codex["branch"], codex["dirty"]), ("development", "main", True))
        self.assertEqual(report["health"]["claude"]["mode"], "stable")

    def test_a_missing_checkout_is_a_broken_override_with_a_way_back(self):
        self.assertExit(0, self.cli("dev", "enable", "codex", "--source", str(self.checkout), version=None))
        subprocess.run(["rm", "-rf", str(self.checkout)], check=True)
        code, report = self.cli_json("dev", "status", version=None)
        self.assertEqual(code, 0)
        self.assertEqual([i["kind"] for i in report["issues"]], ["broken-override"])
        self.assertIn("agent-suite dev disable codex", " ".join(report["messages"]))
        code, status = self.cli_json("status", version=None)
        self.assertIn("broken-override", {i["kind"] for i in status["issues"]})
        self.assertExit(0, self.cli("dev", "disable", "codex", version=None))


class StatusIssuesTest(Versions):
    def kinds(self, *argv: str) -> set[str]:
        _, report = self.cli_json("status", *argv, version=None)
        return {issue["kind"] for issue in report["issues"]}

    def test_pin_drift_is_reported_and_fails_check(self):
        self.install_all()
        self.pin(SHA_B)
        self.assertEqual(self.kinds("--lock-file", str(self.lock)), {"pin-drift"})
        self.assertExit(1, self.cli("check", "--lock-file", str(self.lock), version=None))

    def test_new_links_and_ownership_conflicts_are_told_apart(self):
        self.install_all()
        os.unlink(self.home / ".codex/skills/alpha")
        (self.home / ".claude/CLAUDE.md").unlink()
        (self.home / ".claude/CLAUDE.md").write_text("personal\n")
        self.assertEqual(self.kinds(), {"new-link", "ownership-conflict"})

    def test_missing_content_is_reported(self):
        self.install_all()
        write(self.paths.version(SHA_A) / "skills/alpha/SKILL.md", "changed\n")
        self.assertIn("missing-content", self.kinds())

    def test_an_incomplete_transaction_is_reported(self):
        def crash(stage: str) -> None:
            if stage == "apply:3:after":
                raise Crash(stage)
        with mock.patch.object(it, "_checkpoint", crash), self.assertRaises(Crash):
            self.cli("install", "--harness", "codex")
        self.assertIn("incomplete-transaction", self.kinds())

    def test_upstream_is_queried_only_when_asked(self):
        self.install_all()
        store = FakeStore(self.paths, SHA_B)
        code, report = self.cli_json("status", "--upstream", version=None, services=self.services(store))
        self.assertEqual((code, report["revision"]["upstream"], store.refreshes), (0, SHA_B, 1))
        self.assertExit(0, self.cli("status", version=None))  # offline services would fail any query


class RecoverCommandTest(Sandbox):
    def test_recover_rolls_back_an_interrupted_transaction(self):
        def crash(stage: str) -> None:
            if stage == "apply:3:after":
                raise Crash(stage)
        with mock.patch.object(it, "_checkpoint", crash), self.assertRaises(Crash):
            self.cli("install", "--harness", "codex")
        code, out, _ = self.cli("recover", version=None)
        self.assertEqual(code, 0)
        self.assertIn("rolled back", out)
        self.assertIsNone(it.pending_recovery(self.paths))
        self.assertExit(0, self.cli("recover", version=None))

    def test_recover_refuses_another_writers_journal(self):
        def crash(stage: str) -> None:
            if stage == "apply:3:after":
                raise Crash(stage)
        with mock.patch.object(it, "_checkpoint", crash), self.assertRaises(Crash):
            self.cli("install", "--harness", "codex")
        self.assertExit(4, self.cli("recover", version=None, writer=OTHER_WRITER))
        self.assertTrue(self.paths.journal.exists())


if __name__ == "__main__":
    unittest.main()
