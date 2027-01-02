#!/usr/bin/env python3
"""Tests for install_launcher: which installer runs, handoff to a verified candidate, and journal dispatch.

    python3 scripts/test_install_launcher.py

The end-to-end tests install this repository's installer from a disposable
clone, then run the installed `agent-suite` launcher as a subprocess. A local
bare repository stands in for the approved upstream: the installer reads no
user Git configuration, so the test interpreter's `sitecustomize` points the
revision store at it (`AGENT_SUITE_TEST_UPSTREAM`), and nothing touches the
network.
"""

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import install_bootstrap as ib  # noqa: E402
import install_launcher as il  # noqa: E402
import install_lock  # noqa: E402
import install_state  # noqa: E402
import install_transaction as it  # noqa: E402
from test_install_bootstrap import Template, git  # noqa: E402
from test_install_integration import KILLED, CrashInterpreter  # noqa: E402



def tearDownModule() -> None:
    if Template.directory is not None:
        Template.directory.cleanup()


def meta(root: Path, low: int, high: int) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "install-meta.json").write_text(json.dumps({"min_state_schema": low, "max_state_schema": high}))
    return root


class ChooseInstallerTest(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(os.path.realpath(scratch.name))
        (self.root / "home").mkdir()
        self.paths = install_state.resolve_paths({"HOME": str(self.root / "home")})
        self.running = ib.InstallMeta(1, 1)

    def record_schema(self, schema: int) -> None:
        self.paths.state.mkdir(parents=True, exist_ok=True)
        self.paths.manifest.write_text(json.dumps({"schema_version": schema}))

    def test_a_target_supporting_the_state_runs_itself(self):
        self.record_schema(1)
        choice = il.choose_installer(self.paths, meta(self.root / "target", 1, 2), self.running)
        self.assertEqual(choice.installer, il.TARGET)

    def test_without_state_the_target_runs_itself(self):
        self.assertEqual(il.choose_installer(self.paths, meta(self.root / "target", 2, 2), self.running).installer,
                         il.TARGET)

    def test_a_target_that_cannot_read_the_state_has_the_running_cli_activate_its_content(self):
        self.record_schema(1)
        choice = il.choose_installer(self.paths, meta(self.root / "target", 2, 3), self.running)
        self.assertEqual(choice.installer, il.RUNNING)

    def test_state_the_running_installer_migrates_is_judged_at_its_migrated_schema(self):
        # A schema 1 manifest becomes schema 2 as soon as this installer opens it, before any hand-off,
        # so an installer that reads only schema 1 must not be handed the operation.
        self.record_schema(1)
        choice = il.choose_installer(self.paths, meta(self.root / "target", 1, 1), ib.InstallMeta(1, 2))
        self.assertEqual((choice.installer, choice.schema), (il.RUNNING, 2))
        self.assertEqual(il.choose_installer(self.paths, meta(self.root / "other", 1, 2),
                                             ib.InstallMeta(1, 2)).installer, il.TARGET)

    def test_a_target_without_readable_metadata_is_treated_as_unsupporting(self):
        self.record_schema(1)
        (self.root / "target").mkdir()
        self.assertEqual(il.choose_installer(self.paths, self.root / "target", self.running).installer, il.RUNNING)

    def test_when_neither_supports_the_state_nothing_runs(self):
        self.record_schema(5)
        with self.assertRaises(il.DispatchError) as raised:
            il.choose_installer(self.paths, meta(self.root / "target", 2, 3), self.running)
        self.assertEqual(raised.exception.exit_code, 2)

    def test_only_real_mutations_wait_for_pending_recovery(self):
        for argv in (["install"], ["repair", "--json"], ["update"], ["rollback"], ["prune"], ["recover"],
                     ["dev", "enable", "codex", "--source", "/x"], ["dev", "disable", "codex"]):
            self.assertTrue(il.is_mutating(argv), argv)
        for argv in ([], ["status"], ["check"], ["versions"], ["install", "--dry-run"], ["update", "--help"],
                     ["dev", "status"], ["dev"]):
            self.assertFalse(il.is_mutating(argv), argv)

    def test_only_the_stable_journal_header_is_read(self):
        self.paths.state.mkdir(parents=True)
        writer = {"revision": "ab" * 20, "tree_digest": "sha256:" + "cd" * 32}
        self.paths.journal.write_text(json.dumps({"journal_version": 99, "writer": writer, "future": True}))
        self.assertEqual(il.journal_writer(self.paths), it.Writer(**writer))
        self.paths.journal.write_text("{")
        self.assertIsNone(il.journal_writer(self.paths))


class Installed(unittest.TestCase):
    """A disposable clone installed at its first commit, and a bare upstream the approved URL reaches."""

    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self._cleanup, scratch)
        self.root = Path(os.path.realpath(scratch.name))
        self.home = self.root / "home"
        self.home.mkdir()
        self.checkout = self.root / "agent-suite"
        git(self.root, "clone", "--quiet", str(Template.get()), str(self.checkout))
        self.first = git(self.checkout, "rev-parse", "HEAD")
        self.upstream = self.root / "upstream.git"
        git(self.root, "clone", "--quiet", "--bare", str(self.checkout), str(self.upstream))
        self.environ = {"PATH": f"{CrashInterpreter.get()}:{os.environ.get('PATH', '')}", "HOME": str(self.home),
                        "AGENT_SUITE_TEST_UPSTREAM": self.upstream.as_uri()}
        self.paths = install_state.resolve_paths(self.environ)
        self.lock = self.root / "agent-suite.lock"
        self.assertExit(0, self.run_script(self.checkout / "scripts/install.py", "install"))

    def _cleanup(self, scratch: tempfile.TemporaryDirectory) -> None:
        for directory, _, _ in os.walk(self.root):
            if not os.path.islink(directory):
                os.chmod(directory, 0o700)
        scratch.cleanup()

    def run_script(self, script: Path, *argv: str, environ: dict | None = None) -> subprocess.CompletedProcess:
        environ = environ or self.environ
        python = shutil.which("python3", path=environ["PATH"]) or sys.executable
        return subprocess.run([python, str(script), *argv], env=environ, cwd=self.root,
                              capture_output=True, text=True, check=False)

    def launcher(self, *argv: str, environ: dict | None = None) -> subprocess.CompletedProcess:
        return self.run_script(self.paths.launcher, *argv, environ=environ)

    def assertExit(self, expected: int, result: subprocess.CompletedProcess) -> None:
        self.assertEqual(result.returncode, expected, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}")

    def publish(self, relative: str, content: str) -> str:
        """Commit a change in the clone and push it to the upstream default branch."""
        path = self.checkout / relative
        path.write_text(content)
        git(self.checkout, "commit", "--quiet", "-am", f"test: change {relative}")
        # CI checks out a detached merge commit, so name the branch the upstream serves.
        git(self.checkout, "push", "--quiet", str(self.upstream), "HEAD:refs/heads/main")
        git(self.upstream, "symbolic-ref", "HEAD", "refs/heads/main")
        return git(self.checkout, "rev-parse", "HEAD")

    def failing_at(self, stage: str) -> dict:
        return {**self.environ, "AGENT_SUITE_TEST_FAIL_AT": stage}

    def manifest(self) -> install_state.Manifest:
        return install_state.read_manifest(self.paths)

    def cli_version(self) -> str:
        return Path(os.readlink(self.paths.cli)).name


class UpdateHandoffTest(Installed):
    def test_update_hands_off_to_the_verified_candidate_and_then_promotes_it(self):
        newer = self.publish("skills/architecture/SKILL.md", "newer\n")
        result = self.launcher("update", "--lock-file", str(self.lock), "--json")
        self.assertExit(0, result)
        report = json.loads(result.stdout)  # the candidate's report, and only that
        self.assertEqual(report["revision"]["current_after"], newer)
        self.assertEqual(self.manifest().current, newer)
        self.assertEqual(self.manifest().versions[newer].provenance, "upstream")
        self.assertEqual(install_lock.read_pin(self.lock).revision, newer)
        self.assertEqual(self.cli_version(), newer)
        self.assertEqual((self.home / ".claude/skills/architecture/SKILL.md").read_text(), "newer\n")
        self.assertEqual(self.manifest().history[-1].revision, newer)

    def test_a_second_update_is_a_no_op(self):
        self.publish("skills/architecture/SKILL.md", "newer\n")
        self.assertExit(0, self.launcher("update", "--lock-file", str(self.lock)))
        state = self.paths.manifest.read_bytes(), self.lock.read_bytes()
        result = self.launcher("update", "--lock-file", str(self.lock))
        self.assertExit(0, result)
        self.assertIn("up to date", result.stdout)
        self.assertEqual((self.paths.manifest.read_bytes(), self.lock.read_bytes()), state)

    def test_an_update_with_nothing_to_activate_finishes_an_interrupted_cli_promotion(self):
        newer = self.publish("skills/architecture/SKILL.md", "newer\n")
        self.assertExit(0, self.launcher("update"))
        # As if killed after the transaction committed, before promotion: the marker is still pending.
        ib.point_cli(self.paths, self.first)
        install_state.write_manifest(self.paths, dataclasses.replace(self.manifest(), promotion=newer))

        preview = self.launcher("update", "--dry-run")
        self.assertExit(0, preview)
        self.assertEqual(self.cli_version(), self.first)
        result = self.launcher("update")

        self.assertExit(0, result)
        self.assertIn(f"the CLI now runs the installer of {newer}", result.stdout)
        self.assertEqual(self.cli_version(), newer)
        self.assertEqual(self.manifest().history[-1].revision, newer)

    def test_a_dry_run_never_runs_the_candidate_and_a_failed_candidate_keeps_the_cli(self):
        marker = self.home / "candidate-ran"
        candidate = self.publish("scripts/install.py",
                                 f"import pathlib, sys\npathlib.Path({str(marker)!r}).write_text('ran')\nsys.exit(3)\n")
        preview = self.launcher("update", "--dry-run", "--json")
        self.assertExit(0, preview)
        self.assertEqual(json.loads(preview.stdout)["revision"]["candidate"], candidate)
        self.assertFalse(marker.exists())
        self.assertEqual(self.manifest().current, self.first)

        self.assertExit(3, self.launcher("update"))
        self.assertTrue(marker.exists())  # the handoff reached exactly that candidate
        self.assertEqual(self.cli_version(), self.first)
        self.assertEqual(self.manifest().current, self.first)
        self.assertExit(0, self.launcher("check"))

    def test_rollback_works_offline_and_keeps_the_newer_cli(self):
        newer = self.publish("skills/architecture/SKILL.md", "newer\n")
        self.assertExit(0, self.launcher("update"))
        shutil.rmtree(self.upstream)
        shutil.rmtree(self.paths.cache)
        self.assertExit(0, self.launcher("rollback"))
        self.assertEqual(self.manifest().current, self.first)
        self.assertEqual(self.cli_version(), newer)
        self.assertNotEqual((self.home / ".claude/skills/architecture/SKILL.md").read_text(), "newer\n")


class JournalDispatchTest(Installed):
    def interrupted_bootstrap(self) -> str:
        """Bootstrap a newer commit and kill its installer mid-transaction; return that writer."""
        (self.checkout / "skills/architecture/SKILL.md").write_text("newer\n")
        git(self.checkout, "commit", "--quiet", "-am", "test: newer")
        newer = git(self.checkout, "rev-parse", "HEAD")
        result = self.run_script(self.checkout / "scripts/install.py", "install",
                                 environ=self.failing_at("apply:0:after"))
        self.assertExit(KILLED, result)
        self.assertEqual(json.loads(self.paths.journal.read_text())["writer"]["revision"], newer)
        self.assertEqual(self.cli_version(), self.first)  # the crash window: cli still selects the old one
        return newer

    def test_the_launcher_dispatches_recovery_to_the_journal_writer_first(self):
        self.interrupted_bootstrap()
        result = self.launcher("repair")
        self.assertExit(0, result)
        self.assertIn("recovering the unfinished transaction with its writer", result.stderr)
        self.assertFalse(self.paths.journal.exists())
        self.assertEqual(self.manifest().current, self.first)
        self.assertExit(0, self.launcher("check"))

    def test_a_re_bootstrap_from_another_commit_recovers_through_the_writer(self):
        self.interrupted_bootstrap()
        third = self.checkout / "skills/architecture/SKILL.md"
        third.write_text("third\n")
        git(self.checkout, "commit", "--quiet", "-am", "test: third")
        self.assertExit(0, self.run_script(self.checkout / "scripts/install.py", "install"))
        self.assertFalse(self.paths.journal.exists())
        self.assertEqual((self.home / ".claude/skills/architecture/SKILL.md").read_text(), "third\n")

    def test_read_only_commands_report_without_dispatching(self):
        newer = self.interrupted_bootstrap()
        result = self.launcher("status", "--json")
        self.assertExit(0, result)
        self.assertEqual(json.loads(result.stdout)["pending_recovery"]["writer"]["revision"], newer)
        self.assertTrue(self.paths.journal.exists())

    def test_a_writer_that_no_longer_verifies_leaves_the_journal_and_exits_4(self):
        newer = self.interrupted_bootstrap()
        target = self.paths.version(newer) / "skills/architecture/SKILL.md"
        os.chmod(target.parent, 0o700)
        os.chmod(target, 0o600)
        target.write_text("tampered\n")
        journal = self.paths.journal.read_bytes()
        result = self.launcher("repair")
        self.assertExit(4, result)
        self.assertIn("no longer matches its digest", result.stderr)
        self.assertEqual(self.paths.journal.read_bytes(), journal)

    def test_a_missing_writer_leaves_the_journal_and_exits_4(self):
        newer = self.interrupted_bootstrap()
        ib.remove_tree(self.paths.version(newer))
        result = self.launcher("install")
        self.assertExit(4, result)
        self.assertIn("no longer at", result.stderr)
        self.assertTrue(self.paths.journal.exists())

    def edit_manifest(self, change) -> None:
        data = json.loads(self.paths.manifest.read_text())
        change(data)
        self.paths.manifest.write_text(json.dumps(data))

    def test_a_writer_the_manifest_does_not_record_is_never_run(self):
        newer = self.interrupted_bootstrap()
        marker = self.paths.version(newer) / "scripts/install.py"
        self.edit_manifest(lambda data: (data["versions"].pop(newer), data.update(promotion=None)))
        journal = self.paths.journal.read_bytes()
        result = self.launcher("repair")
        self.assertExit(4, result)
        self.assertIn("not a version the manifest records", result.stderr)
        self.assertNotIn("recovering the unfinished transaction", result.stderr)
        self.assertEqual(self.paths.journal.read_bytes(), journal)
        self.assertTrue(marker.exists())

    def test_a_writer_whose_recorded_digest_differs_from_the_journal_is_never_run(self):
        newer = self.interrupted_bootstrap()
        self.edit_manifest(lambda data: data["versions"][newer].update(digest="sha256:" + "0" * 64))
        result = self.launcher("repair")
        self.assertExit(4, result)
        self.assertIn("recorded digest", result.stderr)
        self.assertTrue(self.paths.journal.exists())

    def test_the_running_version_must_match_its_recorded_digest(self):
        target = self.paths.version(self.first) / "skills/architecture/SKILL.md"
        os.chmod(target.parent, 0o700)
        os.chmod(target, 0o600)
        target.write_text("tampered\n")
        result = self.launcher("status")
        self.assertExit(4, result)
        self.assertIn("no longer matches its recorded digest", result.stderr)


class RunInstallerIsolationTest(unittest.TestCase):
    """Every installer another installer starts ignores the caller's Python environment."""

    def test_the_child_ignores_pythonpath_and_the_user_site_and_writes_no_bytecode(self):
        with tempfile.TemporaryDirectory() as scratch:
            tmp = os.path.realpath(scratch)  # macOS: /var is /private/var
            root, shadow, report = Path(tmp, "version"), Path(tmp, "shadow"), Path(tmp, "report.json")
            (root / "scripts").mkdir(parents=True)
            shadow.mkdir()
            (shadow / "install_state.py").write_text("raise SystemExit('shadowed')\n")
            (root / ib.ENTRY_SCRIPT).write_text(
                "import json, os, sys\n"
                "json.dump({'flags': [sys.flags.ignore_environment, sys.flags.no_user_site,\n"
                "                     sys.flags.dont_write_bytecode],\n"
                "           'path': sys.path, 'handoff': os.environ.get('AGENT_SUITE_BOOTSTRAP_REVISION'),\n"
                "           'argv': sys.argv[1:]}, open(sys.argv[1], 'w'))\n")
            environ = {**os.environ, "PYTHONPATH": str(shadow), ib.HANDOFF: "stale"}
            self.assertEqual(il.run_installer(root, [str(report)], environ), 0)
            seen = json.loads(report.read_text())
            self.assertEqual(seen["flags"], [1, 1, 1])
            self.assertNotIn(str(shadow), seen["path"])
            self.assertEqual(seen["path"][0], str(root / "scripts"))
            self.assertIsNone(seen["handoff"])
            self.assertEqual(il.run_installer(root, [str(report)], environ, handoff="abc"), 0)
            self.assertEqual(json.loads(report.read_text())["handoff"], "abc")
            self.assertFalse(list(root.rglob("__pycache__")))


class DispatchUnitTest(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(os.path.realpath(scratch.name))
        (self.root / "home").mkdir()
        self.paths = install_state.resolve_paths({"HOME": str(self.root / "home")})
        self.sha = "ab" * 20
        version = meta(self.paths.version(self.sha), 1, 2)
        self.writer = it.Writer(self.sha, ib.tree_digest(version))
        install_state.write_manifest(self.paths, install_state.Manifest(
            versions={self.sha: install_state.VersionRecord("local", self.writer.tree_digest)}))
        self.paths.journal.write_text(json.dumps({"writer": self.writer.to_json()}))
        self.running = it.Writer("cd" * 20, "sha256:" + "ef" * 32)

    def test_a_writer_that_cannot_run_recover_fails_clearly_and_keeps_the_journal(self):
        with self.assertRaises(il.DispatchError) as raised:
            il.dispatch_recovery(self.paths, self.running, {}, runner=lambda root, argv, environ: 2)
        self.assertEqual(raised.exception.exit_code, 4)
        self.assertIn("could not run recover", str(raised.exception))
        self.assertTrue(self.paths.journal.exists())

    def test_a_verified_recorded_writer_recovers_with_the_named_lock_file(self):
        calls = []
        code = il.dispatch_recovery(self.paths, self.running, {}, argv=["update", "--lock-file=pin.lock"],
                                    runner=lambda root, argv, environ: calls.append((root, argv)) or 0)
        self.assertEqual(code, 0)
        self.assertEqual(calls, [(self.paths.version(self.sha), ["recover", "--lock-file", os.path.abspath("pin.lock")])])


if __name__ == "__main__":
    unittest.main()
