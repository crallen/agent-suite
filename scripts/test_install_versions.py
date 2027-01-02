#!/usr/bin/env python3
"""End-to-end tests of stable transitions across suite versions, through the real entry points.

    python3 scripts/test_install_versions.py

Each test bootstraps `python3 scripts/install.py install` from a disposable
clone, then drives the installed `agent-suite` launcher as a subprocess,
with a disposable HOME, XDG roots and a PATH holding only Git and Python
(`test_install_integration.Installation`). A local bare repository stands in
for the approved upstream: the installer reads no user Git configuration, so
the test interpreter's `sitecustomize` points the revision store at it
(`AGENT_SUITE_TEST_UPSTREAM`), and nothing touches the network. Deleting that
repository makes the upstream unreachable.

Interruptions are injected through a `sitecustomize` module in the
site-packages of a throwaway virtual environment first on PATH, so every
installer the launcher starts, isolated with `-E -s`, still loads it. It
replaces
`install_transaction._checkpoint`, as the integration tests do, and also
wraps CLI promotion, so a test can kill the running CLI after the candidate
committed but before the `cli` link or the launcher moved.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import install_bootstrap as ib  # noqa: E402
import install_lock  # noqa: E402
import install_state  # noqa: E402
from test_install_integration import (  # noqa: E402,F401
    HOOK_FINDER, HOOK_PREAMBLE, KILLED, CrashInterpreter, Installation, git, tearDownModule)

SKILL = "---\nname: {name}\ndescription: test skill\n---\nBody.\n"
INCOMPATIBLE_META = '{"min_state_schema": 3, "max_state_schema": 3}\n'
# A skill and every platform link to it, so the commit stays exportable.
REMOVE_ARCHITECTURE = {"skills/architecture": None, "platforms/codex/skills/architecture": None,
                       "platforms/antigravity/skills/architecture": None}

# Replaces install_transaction._checkpoint, and fails CLI promotion at named points:
# "promote:before" on entry to install_launcher.promote_cli, "promote:launcher" after
# the `cli` link moved and before the launcher is replaced.
HOOK = HOOK_PREAMBLE + textwrap.dedent('''\


    def patch_launcher(module):
        promote = module.promote_cli

        def promote_cli(*args, **kwargs):
            fail("promote:before")
            return promote(*args, **kwargs)

        module.promote_cli = promote_cli


    def patch_bootstrap(module):
        place = module.place_launcher

        def place_launcher(*args, **kwargs):
            fail("promote:launcher")
            return place(*args, **kwargs)

        module.place_launcher = place_launcher


    PATCHES = {"install_transaction": patch_transaction, "install_launcher": patch_launcher,
               "install_bootstrap": patch_bootstrap, "install_versions": patch_versions}
''') + HOOK_FINDER


class Versions(Installation):
    """An installation of the clone's first commit, and a bare upstream the approved URL reaches."""

    def setUp(self) -> None:
        super().setUp()
        git(self.checkout, "config", "maintenance.auto", "false")
        self.first = self.sha
        self.upstream = self.root / "upstream.git"
        git(self.root, "clone", "--quiet", "--bare", str(self.checkout), str(self.upstream))
        self.environ = {**self.environ, "PATH": f"{CrashInterpreter.get(HOOK)}:{self.environ['PATH']}",
                        "AGENT_SUITE_TEST_UPSTREAM": self.upstream.as_uri()}
        (self.root / "dotfiles").mkdir()
        self.lock = self.root / "dotfiles/agent-suite.lock"
        self.install()

    # ------------------------------------------------------------ running

    def launcher(self, *argv: str, environ: dict | None = None) -> subprocess.CompletedProcess:
        """Run the installed launcher by its shebang, found through PATH."""
        base = environ or self.environ
        environ = {**base, "PATH": f"{self.paths.launcher.parent}:{base['PATH']}"}
        return subprocess.run(["agent-suite", *argv], env=environ, cwd=self.root,
                              capture_output=True, text=True, check=False)

    def failing_at(self, stage: str, mode: str = "kill") -> dict:
        return {**self.environ,
                "AGENT_SUITE_TEST_FAIL_AT": stage, "AGENT_SUITE_TEST_FAIL_MODE": mode}

    def update(self, *argv: str) -> subprocess.CompletedProcess:
        result = self.launcher("update", *argv)
        self.assertExit(0, result)
        return result

    # ------------------------------------------------------------ upstream

    def publish(self, message: str, changes: dict[str, str | None]) -> str:
        """Commit `changes` (path -> content, None to delete) in the clone and push them upstream."""
        for relative, content in changes.items():
            path = self.checkout / relative
            if content is None:
                git(self.checkout, "rm", "--quiet", "-r", "--", relative)
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
            git(self.checkout, "add", "--", relative)
        git(self.checkout, "commit", "--quiet", "-m", f"test: {message}")
        git(self.checkout, "push", "--quiet", str(self.upstream), "HEAD:refs/heads/main")
        git(self.upstream, "symbolic-ref", "HEAD", "refs/heads/main")
        return git(self.checkout, "rev-parse", "HEAD")

    def publish_skill(self, name: str) -> str:
        """Publish a new skill shared with every platform, as the suite links its skills."""
        for platform in ("codex", "antigravity"):
            link = self.checkout / "platforms" / platform / "skills" / name
            os.symlink(f"../../../skills/{name}", link)
            git(self.checkout, "add", "--", str(link.relative_to(self.checkout)))
        return self.publish(f"add {name}", {f"skills/{name}/SKILL.md": SKILL.format(name=name)})

    def go_offline(self) -> None:
        """Make the upstream unreachable and empty the disposable cache."""
        shutil.rmtree(self.upstream)
        shutil.rmtree(self.paths.cache, ignore_errors=True)

    # ------------------------------------------------------------ state

    def manifest(self) -> install_state.Manifest:
        return install_state.read_manifest(self.paths)

    def cli_version(self) -> str:
        return Path(os.readlink(self.paths.cli)).name

    def pin(self) -> str:
        return install_lock.read_pin(self.lock).revision

    def write_pin(self, sha: str) -> bytes:
        self.lock.write_text(install_lock.Pin(sha).to_text())
        return self.lock.read_bytes()

    def assertStable(self, sha: str, harnesses=install_state.HARNESSES) -> None:
        self.assertEqual(self.manifest().current, sha)
        for harness in harnesses:
            self.assertLinked(harness, sha)


# ---------------------------------------------------------------- tests


class UpgradeTest(Versions):
    def test_update_activates_the_upstream_branch_reconciles_membership_and_moves_the_pin(self):
        newer = self.publish("membership", {"skills/zz-added/SKILL.md": SKILL.format(name="zz-added"),
                                            **REMOVE_ARCHITECTURE})

        self.update("--lock-file", str(self.lock))

        self.assertStable(newer)
        self.assertTrue(os.path.islink(self.home / ".claude/skills/zz-added"))
        self.assertFalse(os.path.lexists(self.home / ".claude/skills/architecture"))
        self.assertEqual(self.pin(), newer)
        self.assertEqual(self.cli_version(), newer)
        manifest = self.manifest()
        self.assertEqual([h.revision for h in manifest.history], [self.first, newer])
        self.assertEqual(manifest.versions[newer].provenance, "upstream")
        self.assertExit(0, self.launcher("check", "--lock-file", str(self.lock)))

    def test_a_failed_update_restores_the_activation_the_pin_and_the_cli(self):
        pinned = self.write_pin(self.first)
        before = self.managed_identities()
        manifest = self.paths.manifest.read_bytes()
        newer = self.publish_skill("zz-added")

        result = self.launcher("update", "--lock-file", str(self.lock),
                               environ=self.failing_at("apply:1:after", mode="raise"))

        self.assertExit(3, result)
        self.assertIn(f"the CLI stays at {self.first}", result.stderr)
        self.assertEqual(self.lock.read_bytes(), pinned)
        self.assertStable(self.first)
        self.assertEqual(self.cli_version(), self.first)
        self.assertEqual(set(self.managed_identities()), set(before))
        self.assertFalse(os.path.lexists(self.home / ".claude/skills/zz-added"))
        self.assertFalse(os.path.lexists(self.paths.journal))
        # Only the provenance the CLI established before the handoff is kept.
        before_state, after_state = json.loads(manifest), json.loads(self.paths.manifest.read_bytes())
        self.assertEqual(set(after_state.pop("versions")) - set(before_state.pop("versions")), {newer})
        self.assertEqual(after_state, before_state)
        self.assertExit(0, self.launcher("check", "--lock-file", str(self.lock)))

        self.update("--lock-file", str(self.lock))  # the same update succeeds once nothing fails
        self.assertStable(newer)
        self.assertEqual(self.pin(), newer)

    def test_an_unchanged_healthy_installation_is_a_no_op(self):
        newer = self.publish_skill("zz-added")
        self.update("--lock-file", str(self.lock))
        before = self.managed_identities()
        state = self.paths.manifest.read_bytes(), self.lock.read_bytes()

        result = self.update("--lock-file", str(self.lock))

        self.assertIn("up to date", result.stdout)
        self.assertEqual(self.managed_identities(), before)
        self.assertEqual((self.paths.manifest.read_bytes(), self.lock.read_bytes()), state)
        self.assertStable(newer)

    def test_an_unreachable_upstream_fails_the_update_before_anything_changes(self):
        self.publish_skill("zz-added")
        self.go_offline()
        before = self.managed_identities()
        manifest = self.paths.manifest.read_bytes()

        result = self.launcher("update", "--lock-file", str(self.lock))

        self.assertExit(1, result)
        self.assertEqual(self.managed_identities(), before)
        self.assertEqual(self.paths.manifest.read_bytes(), manifest)
        self.assertFalse(os.path.lexists(self.lock))


class PinTest(Versions):
    def test_the_pin_is_untouched_until_the_activation_verifies(self):
        pinned = self.write_pin(self.first)
        newer = self.publish_skill("zz-added")

        # Killed before verification the pin is untouched; after it, written but not committed.
        for stage, written in (("apply:1:after", self.first), ("commit:before-manifest", newer)):
            with self.subTest(stage=stage):
                result = self.launcher("update", "--lock-file", str(self.lock), environ=self.failing_at(stage))
                self.assertExit(KILLED, result)
                self.assertEqual(self.pin(), written)

                # recovery restores the pin with everything else, once the owner names the pin file again
                self.assertExit(0, self.launcher("repair", "--lock-file", str(self.lock)))
                self.assertEqual(self.lock.read_bytes(), pinned)
                self.assertStable(self.first)

    def test_a_failed_pin_write_rolls_back_the_activation(self):
        pinned = self.write_pin(self.first)
        self.publish_skill("zz-added")

        for stage in ("pin:before", "pin:after"):
            with self.subTest(stage=stage):
                result = self.launcher("update", "--lock-file", str(self.lock),
                                       environ=self.failing_at(stage, mode="raise"))
                self.assertExit(3, result)
                self.assertEqual(self.lock.read_bytes(), pinned)
                self.assertStable(self.first)
                self.assertEqual(self.cli_version(), self.first)
                self.assertFalse(os.path.lexists(self.paths.journal))

    def test_a_crash_after_the_pin_write_is_rolled_back_with_the_activation(self):
        pinned = self.write_pin(self.first)
        newer = self.publish_skill("zz-added")

        self.assertExit(KILLED, self.launcher("update", "--lock-file", str(self.lock),
                                              environ=self.failing_at("pin:after")))
        self.assertEqual(self.pin(), newer)  # written, but not committed
        journal = self.paths.journal.read_bytes()

        unnamed = self.launcher("repair")  # the journal alone cannot prove which file is the pin
        self.assertExit(4, unnamed)
        self.assertIn(f"recover --lock-file {self.lock}", unnamed.stderr)
        self.assertEqual((self.paths.journal.read_bytes(), self.pin()), (journal, newer))

        self.assertExit(0, self.launcher("recover", "--lock-file", str(self.lock)))
        self.assertEqual(self.lock.read_bytes(), pinned)
        self.assertStable(self.first)

    def test_a_user_edit_to_the_pin_before_recovery_is_preserved(self):
        self.write_pin(self.first)
        newer = self.publish_skill("zz-added")
        self.assertExit(KILLED, self.launcher("update", "--lock-file", str(self.lock),
                                              environ=self.failing_at("pin:after")))
        self.assertEqual(self.pin(), newer)
        edited = self.write_pin("0123456789abcdef0123456789abcdef01234567")
        journal = self.paths.journal.read_bytes()

        result = self.launcher("repair", "--lock-file", str(self.lock))

        self.assertExit(4, result)
        self.assertIn(str(self.lock), result.stderr)
        self.assertEqual(self.lock.read_bytes(), edited)
        self.assertEqual(self.paths.journal.read_bytes(), journal)

    def test_rollback_with_the_lock_file_restores_the_previous_pin(self):
        self.write_pin(self.first)
        newer = self.publish_skill("zz-added")
        self.update("--lock-file", str(self.lock))
        self.assertEqual(self.pin(), newer)

        self.assertExit(0, self.launcher("rollback", "--lock-file", str(self.lock)))

        self.assertEqual(self.pin(), self.first)
        self.assertStable(self.first)
        self.assertEqual(self.manifest().versions[self.first].provenance, "upstream")  # checked before pinning
        self.assertExit(0, self.launcher("check", "--lock-file", str(self.lock)))

    def test_offline_rollback_with_the_lock_file_needs_an_upstream_version(self):
        newer = self.publish_skill("zz-added")
        self.update("--lock-file", str(self.lock))
        self.publish_skill("zz-second")
        self.update("--lock-file", str(self.lock))
        self.go_offline()

        self.assertExit(0, self.launcher("rollback", "--lock-file", str(self.lock)))
        self.assertEqual(self.pin(), newer)
        self.assertStable(newer)

        # The bootstrap's own commit is `local` and the upstream is gone: it cannot become the pin.
        before = self.managed_identities(), self.lock.read_bytes(), self.paths.manifest.read_bytes()
        result = self.launcher("rollback", "--revision", self.first, "--lock-file", str(self.lock))
        self.assertExit(1, result)
        self.assertIn("cannot fetch the default branch", result.stderr)  # the ancestry check a local pin needs
        self.assertEqual((self.managed_identities(), self.lock.read_bytes(), self.paths.manifest.read_bytes()),
                         before)


    def test_a_reachable_upstream_that_withdrew_the_commit_is_not_treated_as_offline(self):
        newer = self.publish_skill("zz-added")
        self.update("--lock-file", str(self.lock))
        self.publish_skill("zz-second")
        self.update("--lock-file", str(self.lock))
        git(self.upstream, "update-ref", "refs/heads/main", self.first)  # a force-push withdraws both
        git(self.upstream, "reflog", "expire", "--expire=now", "--all")
        git(self.upstream, "gc", "--quiet", "--prune=now")
        shutil.rmtree(self.paths.cache, ignore_errors=True)

        pinned = self.lock.read_bytes()
        result = self.launcher("rollback", "--lock-file", str(self.lock))
        self.assertExit(1, result)
        self.assertNotIn("cannot be reached", result.stdout + result.stderr)
        self.assertEqual(self.lock.read_bytes(), pinned)
        self.assertNotEqual(self.pin(), newer)


class OfflineRollbackTest(Versions):
    def test_rollback_returns_to_a_retained_version_without_cache_or_remote(self):
        newer = self.publish("membership", {"skills/zz-added/SKILL.md": SKILL.format(name="zz-added"),
                                            **REMOVE_ARCHITECTURE})
        self.update()
        self.go_offline()
        shutil.rmtree(self.checkout)

        self.assertExit(0, self.launcher("rollback"))

        self.assertEqual(self.manifest().current, self.first)
        self.assertEqual(os.readlink(self.paths.current), str(self.paths.version(self.first)))
        self.assertTrue(os.path.islink(self.home / ".claude/skills/architecture"))  # membership both ways
        self.assertFalse(os.path.lexists(self.home / ".claude/skills/zz-added"))
        self.assertEqual(self.cli_version(), newer)  # rollback keeps the compatible CLI
        self.assertExit(0, self.launcher("check"))

        self.assertExit(0, self.launcher("rollback", "--revision", newer))
        self.assertEqual(self.manifest().current, newer)
        self.assertTrue(os.path.islink(self.home / ".claude/skills/zz-added"))
        self.assertFalse(os.path.lexists(self.home / ".claude/skills/architecture"))
        self.assertEqual([h.revision for h in self.manifest().history], [self.first, newer, self.first, newer])
        self.assertExit(0, self.launcher("check"))

    def test_rollback_refuses_a_version_that_is_not_retained_or_changed(self):
        newer = self.publish_skill("zz-added")
        self.update()
        self.go_offline()
        before = self.managed_identities()

        self.assertExit(1, self.launcher("rollback", "--revision", "0123456789abcdef0123456789abcdef01234567"))
        target = self.paths.version(self.first) / "skills/architecture/SKILL.md"
        os.chmod(target.parent, 0o700)
        os.chmod(target, 0o600)
        target.write_text("tampered\n")
        self.assertExit(1, self.launcher("rollback"))

        self.assertEqual(self.managed_identities(), before)
        self.assertEqual(self.manifest().current, newer)


class RetentionTest(Versions):
    def activate_three_more(self) -> list[str]:
        shas = []
        for name in ("zz-one", "zz-two", "zz-three"):
            shas.append(self.publish_skill(name))
            self.update()
        return shas

    def test_prune_dry_run_previews_and_prune_removes_only_versions_outside_retention(self):
        second, third, fourth = self.activate_three_more()
        state = self.paths.manifest.read_bytes()

        preview = self.report(self.launcher("prune", "--dry-run", "--json"))

        actions = {v["revision"]: v["action"] for v in preview["versions"]}
        self.assertEqual(actions, {self.first: "remove", second: "keep", third: "keep", fourth: "keep"})
        self.assertTrue(self.paths.version(self.first).is_dir())
        self.assertEqual(self.paths.manifest.read_bytes(), state)

        self.assertExit(0, self.launcher("prune"))

        self.assertFalse(os.path.lexists(self.paths.version(self.first)))
        self.assertEqual(set(self.manifest().versions), {second, third, fourth})
        for sha in (second, third, fourth):
            self.assertTrue(self.paths.version(sha).is_dir())
        self.assertStable(fourth)
        self.assertExit(0, self.launcher("rollback", "--revision", second))  # retained ones still roll back
        self.assertExit(0, self.launcher("check"))

    def test_versions_reports_what_protects_each_revision(self):
        second, third, fourth = self.activate_three_more()
        self.write_pin(fourth)

        report = self.report(self.launcher("versions", "--lock-file", str(self.lock), "--json"))

        listed = {v["revision"]: v for v in report["versions"]}
        self.assertEqual(set(listed), {self.first, second, third, fourth})
        self.assertEqual(set(listed[fourth]["marks"]), {"current", "cli", "pinned", "installer"})
        self.assertIn("recent activation", listed[second]["reasons"])
        self.assertEqual(listed[self.first]["provenance"], "local")
        self.assertEqual(listed[fourth]["provenance"], "upstream")
        self.assertEqual(report["revision"]["retained_versions"], 4)

    def test_the_cli_version_survives_pruning_when_newer_installers_cannot_read_the_state(self):
        # Candidates that cannot read schema 1 get their content activated by the installed CLI,
        # which is never promoted away from, so the first version stays protected as `cli` alone.
        self.publish("newer state format", {"install-meta.json": INCOMPATIBLE_META})
        self.update()
        for name in ("zz-one", "zz-two"):
            self.publish_skill(name)
            self.update()
        self.assertEqual(self.cli_version(), self.first)
        self.assertEqual(len(self.manifest().history), 4)

        preview = self.report(self.launcher("prune", "--dry-run", "--json"))
        first = next(v for v in preview["versions"] if v["revision"] == self.first)
        self.assertEqual((first["action"], first["reasons"]), ("keep", ["cli", "running installer"]))
        self.assertExit(0, self.launcher("prune"))

        self.assertTrue(self.paths.version(self.first).is_dir())
        self.assertIn(self.first, self.manifest().versions)
        self.assertExit(0, self.launcher("check"))

    def test_the_writer_of_an_unfinished_journal_is_protected(self):
        *_, fourth = self.activate_three_more()
        result = self.bootstrap("install", "--revision", self.first, environ=self.failing_at("apply:0:before"))
        self.assertExit(KILLED, result)
        self.assertEqual(json.loads(self.paths.journal.read_text())["writer"]["revision"], self.first)

        preview = self.report(self.launcher("prune", "--dry-run", "--json"))

        first = next(v for v in preview["versions"] if v["revision"] == self.first)
        self.assertEqual((first["action"], first["reasons"]), ("keep", ["pending CLI promotion", "journal writer"]))
        self.assertExit(0, self.launcher("repair"))  # dispatches recovery to that writer
        self.assertFalse(os.path.lexists(self.paths.journal))
        self.assertStable(fourth)


class DevelopmentIsolationTest(Versions):
    def setUp(self) -> None:
        super().setUp()
        self.dev = self.root / "projects/agent-suite"
        git(self.root, "clone", "--quiet", str(self.checkout), str(self.dev))
        self.assertExit(0, self.launcher("dev", "enable", "codex", "--source", str(self.dev)))

    def assertDevelopment(self) -> None:
        self.assertEqual(os.readlink(self.paths.active_link("codex")), str(self.dev))
        link = self.home / ".codex/skills/architecture"
        self.assertTrue(Path(os.path.realpath(link)).is_relative_to(self.dev))
        self.assertEqual(self.manifest().harnesses["codex"].mode, "development")

    def test_the_override_survives_update_and_rollback_while_other_harnesses_move(self):
        self.assertDevelopment()
        newer = self.publish_skill("zz-added")

        result = self.update("--lock-file", str(self.lock))

        self.assertIn(f"codex stays on its development checkout {self.dev}", result.stderr + result.stdout)
        self.assertStable(newer, ("claude", "antigravity"))
        self.assertDevelopment()
        self.assertFalse(os.path.lexists(self.home / ".codex/skills/zz-added"))

        self.assertExit(0, self.launcher("rollback"))
        self.assertStable(self.first, ("claude", "antigravity"))
        self.assertDevelopment()

    def test_disabling_the_override_restores_the_latest_stable_membership(self):
        newer = self.publish_skill("zz-added")
        self.update()
        pinned = self.write_pin(newer)

        self.assertExit(0, self.launcher("dev", "disable", "codex"))

        self.assertLinked("codex", newer)
        self.assertTrue(os.path.islink(self.home / ".codex/skills/zz-added"))
        self.assertEqual(self.manifest().harnesses["codex"].mode, "stable")
        self.assertEqual(self.lock.read_bytes(), pinned)
        self.assertExit(0, self.launcher("check"))

    def test_dirty_and_missing_checkouts_are_reported_and_never_replaced(self):
        (self.dev / "skills/architecture/SKILL.md").write_text("uncommitted\n")
        status = self.report(self.launcher("dev", "status", "--json"))
        self.assertTrue(status["health"]["codex"]["dirty"])
        self.assertEqual(status["health"]["claude"]["mode"], "stable")

        shutil.rmtree(self.dev)
        status = self.report(self.launcher("dev", "status", "--json"))
        self.assertIn("broken-override", {i["kind"] for i in status["issues"]})
        self.assertExit(1, self.launcher("check", "--harness", "codex"))

        newer = self.publish_skill("zz-added")
        self.update()
        self.assertStable(newer, ("claude", "antigravity"))
        self.assertEqual(self.manifest().harnesses["codex"].source, str(self.dev))  # never silently replaced

        self.assertExit(0, self.launcher("dev", "disable", "codex"))
        self.assertLinked("codex", newer)
        self.assertExit(0, self.launcher("check"))


class CrossVersionTest(Versions):
    """Section 3: two distinct installer versions, interrupted handoffs, and an empty cache."""

    RECOVERED = "rolled back by the second installer"

    def publish_second_installer(self) -> str:
        """Publish an installer that differs from the first: a wider state range, a recovery marker, a new launcher."""
        cli = (self.checkout / "scripts/install_cli.py").read_text()
        original = '"restored": "the unfinished transaction was rolled back"'
        self.assertIn(original, cli)
        launcher = (self.checkout / "scripts/agent-suite").read_text()
        self.publish("second installer", {
            "install-meta.json": '{"min_state_schema": 1, "max_state_schema": 3}\n',
            "scripts/install_cli.py": cli.replace(original, f'"restored": "the unfinished transaction was {self.RECOVERED}"'),
            "scripts/agent-suite": launcher + "# second installer\n",
        })
        return self.publish_skill("zz-added")

    def test_an_interrupted_update_is_recovered_by_its_writer_while_the_old_cli_stays_usable(self):
        launcher = self.paths.launcher.read_bytes()
        candidate = self.publish_second_installer()

        result = self.launcher("update", environ=self.failing_at("apply:1:after"))

        self.assertExit(KILLED, result)
        self.assertEqual(json.loads(self.paths.journal.read_text())["writer"]["revision"], candidate)
        self.assertEqual(self.cli_version(), self.first)
        self.assertEqual(self.paths.launcher.read_bytes(), launcher)
        self.go_offline()

        status = self.report(self.launcher("status", "--json"))  # the first installer still runs
        self.assertEqual(status["revision"]["installer"], self.first)
        self.assertEqual(status["pending_recovery"]["writer"]["revision"], candidate)
        self.assertExit(1, self.launcher("check"))
        versions = self.report(self.launcher("versions", "--json"))
        writer = next(v for v in versions["versions"] if v["revision"] == candidate)
        self.assertIn("journal writer", writer["reasons"])

        result = self.launcher("repair")

        self.assertExit(0, result)
        self.assertIn(f"recovering the unfinished transaction with its writer {candidate}", result.stderr)
        self.assertIn(self.RECOVERED, result.stdout)  # the candidate's own recovery code ran
        self.assertFalse(os.path.lexists(self.paths.journal))
        self.assertStable(self.first)
        self.assertEqual(self.cli_version(), self.first)
        self.assertEqual(self.paths.launcher.read_bytes(), launcher)
        self.assertExit(0, self.launcher("check"))

    def test_an_interrupted_cli_promotion_keeps_a_working_cli_and_the_next_update_finishes_it(self):
        first_launcher = self.paths.launcher.read_bytes()
        candidate = self.publish_second_installer()
        second_launcher = self.paths.version(candidate) / "scripts/agent-suite"

        for stage, cli in (("promote:before", self.first), ("promote:launcher", candidate)):
            with self.subTest(stage=stage):
                result = self.launcher("update", environ=self.failing_at(stage))

                self.assertExit(KILLED, result)
                self.assertStable(candidate)  # the candidate's transaction committed
                self.assertFalse(os.path.lexists(self.paths.journal))
                self.assertEqual(self.cli_version(), cli)
                self.assertEqual(self.paths.launcher.read_bytes(), first_launcher)
                self.assertExit(0, self.launcher("check"))
                self.assertEqual(self.report(self.launcher("status", "--json"))["revision"]["installer"], cli)

                shutil.rmtree(self.paths.cache)
                result = self.update()

                self.assertIn("only the CLI promotion was finished", result.stdout)
                self.assertEqual(self.cli_version(), candidate)
                self.assertEqual(self.paths.launcher.read_bytes(), second_launcher.read_bytes())
                self.assertStable(candidate)
                # Back to the first installer, as on a machine that never updated, for the next stage.
                self.assertExit(0, self.bootstrap("install", "--revision", self.first))
                self.assertEqual(self.cli_version(), self.first)
                self.assertEqual(self.paths.launcher.read_bytes(), first_launcher)

    def test_a_checkout_whose_installer_cannot_read_the_state_is_rejected_before_mutation(self):
        path = self.checkout / "install-meta.json"
        path.write_text(INCOMPATIBLE_META)
        git(self.checkout, "commit", "--quiet", "-am", "test: newer state format")
        newer = git(self.checkout, "rev-parse", "HEAD")
        before = self.managed_identities()
        manifest = self.paths.manifest.read_bytes()

        result = self.bootstrap("install")

        self.assertExit(2, result)
        self.assertIn("state schema 2 is outside the range", result.stderr)
        self.assertFalse(os.path.lexists(self.paths.version(newer)))
        self.assertEqual(self.managed_identities(), before)
        self.assertEqual(self.paths.manifest.read_bytes(), manifest)

    def test_an_update_whose_installer_cannot_read_the_state_keeps_the_running_cli(self):
        ran = self.home / "candidate-ran"
        candidate = self.publish("newer state format", {
            "install-meta.json": INCOMPATIBLE_META,
            "scripts/install.py": f"import pathlib, sys\npathlib.Path({str(ran)!r}).write_text('ran')\nsys.exit(3)\n",
        })
        launcher = self.paths.launcher.read_bytes()

        result = self.update("--lock-file", str(self.lock))

        self.assertFalse(ran.exists())  # the candidate's code never ran
        self.assertIn("does not support state schema 2", result.stdout)
        self.assertStable(candidate)
        self.assertEqual(self.pin(), candidate)
        self.assertEqual(self.cli_version(), self.first)
        self.assertEqual(self.paths.launcher.read_bytes(), launcher)
        self.assertExit(0, self.launcher("check", "--lock-file", str(self.lock)))
        self.assertExit(0, self.launcher("rollback", "--lock-file", str(self.lock)))
        self.assertStable(self.first)


# The first standalone installer, which writes state schema 1 with no version digests. CI checks out
# full history so this commit is present; the migration from its state is what this tests.
SCHEMA_1_INSTALLER = "842bb4fc453818aa2b5ffccd3509512e0afda9b6"


class StateMigrationTest(Installation):
    """Section 3: state written by the schema 1 installer is migrated by this one, also after an interruption."""

    def setUp(self) -> None:
        super().setUp()
        self.environ = {**self.environ, "PATH": f"{CrashInterpreter.get(HOOK)}:{self.environ['PATH']}"}
        self.older = self.root / "older"
        git(self.root, "clone", "--quiet", str(self.checkout), str(self.older))
        git(self.older, "checkout", "--quiet", "--detach", SCHEMA_1_INSTALLER)

    def test_schema_1_state_is_migrated_and_the_older_installer_then_refuses_it(self):
        self.assertExit(0, self.run_script(self.older / "scripts/install.py", "install"))
        raw = self.paths.manifest.read_bytes()
        written = json.loads(raw)
        self.assertEqual(written["schema_version"], 1)
        self.assertEqual(written["versions"], {SCHEMA_1_INSTALLER: {"provenance": "local"}})

        # Killed mid-migration: the manifest is still exactly what the older installer wrote.
        self.assertExit(KILLED, self.bootstrap("install", environ={**self.environ,
                                                                   "AGENT_SUITE_TEST_FAIL_AT": "state:migrate"}))
        self.assertEqual(self.paths.manifest.read_bytes(), raw)
        self.assertEqual(self.cli_version(), SCHEMA_1_INSTALLER)

        self.install()
        migrated = self.manifest()
        self.assertEqual(json.loads(self.paths.manifest.read_text())["schema_version"], 2)
        self.assertEqual(migrated.versions[SCHEMA_1_INSTALLER],
                         install_state.VersionRecord("local", ib.tree_digest(self.paths.version(SCHEMA_1_INSTALLER))))
        self.assertEqual(migrated.current, self.sha)
        self.assertEqual(self.cli_version(), self.sha)

        refused = self.run_script(self.older / "scripts/install.py", "install")
        self.assertExit(2, refused)
        self.assertIn("state schema 2", refused.stderr)

        # Its version stays a verified, offline rollback target for the migrated state.
        shutil.rmtree(self.paths.cache, ignore_errors=True)
        self.assertExit(0, self.launcher("rollback"))
        self.assertEqual(self.manifest().current, SCHEMA_1_INSTALLER)
        self.assertEqual(self.cli_version(), self.sha)

    def manifest(self) -> install_state.Manifest:
        return install_state.read_manifest(self.paths)

    def cli_version(self) -> str:
        return Path(os.readlink(self.paths.cli)).name


if __name__ == "__main__":
    unittest.main()
