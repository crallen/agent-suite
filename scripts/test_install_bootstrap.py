#!/usr/bin/env python3
"""Tests for the standalone bootstrap: install.py from a disposable clone, then the launcher alone.

    python3 scripts/test_install_bootstrap.py

Each test clones this repository into a scratch directory, commits the
working tree's installer files there so the clone carries the code under
test, and installs into a disposable HOME.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import install_bootstrap as ib  # noqa: E402
import install_state  # noqa: E402

REPOSITORY = Path(__file__).resolve().parent.parent
# Working-tree files the clone must carry so it installs the code under test.
UNDER_TEST = ["install-meta.json", "scripts/agent-suite", "scripts/install.py",
              *(p.relative_to(REPOSITORY).as_posix() for p in sorted((REPOSITORY / "scripts").glob("install_*.py")))]
OLDER_PYTHON = shutil.which("python3.11")
AS_ROOT = hasattr(os, "geteuid") and os.geteuid() == 0


def git(cwd: Path, *args: str) -> str:
    environ = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    environ.update({"GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com",
                    "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.com"})
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True,
                          env=environ, stdin=subprocess.DEVNULL).stdout.strip()


class Template:
    """One clone of this repository with the installer under test committed, shared by every test."""

    directory: tempfile.TemporaryDirectory | None = None
    path: Path

    @classmethod
    def get(cls) -> Path:
        if cls.directory is None:
            cls.directory = tempfile.TemporaryDirectory()
            cls.path = Path(os.path.realpath(cls.directory.name)) / "template"
            git(REPOSITORY.parent, "clone", "--quiet", "--no-local", str(REPOSITORY), str(cls.path))
            # Detached auto-maintenance after the commit below would race every hardlinking clone.
            git(cls.path, "config", "maintenance.auto", "false")
            for relative in UNDER_TEST:
                target = cls.path / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(REPOSITORY / relative, target)
            git(cls.path, "add", "--", *UNDER_TEST)
            git(cls.path, "commit", "--quiet", "--allow-empty", "-m", "test: installer under test")
        return cls.path


def tearDownModule() -> None:
    if Template.directory is not None:
        Template.directory.cleanup()


class Bootstrap(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self._cleanup, scratch)
        self.root = Path(os.path.realpath(scratch.name))
        self.home = self.root / "home"
        self.home.mkdir()
        self.checkout = self.root / "agent-suite"
        git(self.root, "clone", "--quiet", str(Template.get()), str(self.checkout))
        self.sha = git(self.checkout, "rev-parse", "HEAD")
        self.environ = {"PATH": os.environ.get("PATH", ""), "HOME": str(self.home)}
        self.paths = install_state.resolve_paths(self.environ)

    def _cleanup(self, scratch: tempfile.TemporaryDirectory) -> None:
        if self.root.exists():
            for directory, _, _ in os.walk(self.root):
                if not os.path.islink(directory):
                    os.chmod(directory, 0o700)
        scratch.cleanup()

    def run_script(self, script: Path, *argv: str, python: str = sys.executable,
                   environ: dict | None = None) -> subprocess.CompletedProcess:
        return subprocess.run([python, str(script), *argv], env=environ or self.environ, cwd=self.root,
                              capture_output=True, text=True, check=False)

    def bootstrap(self, *argv: str) -> subprocess.CompletedProcess:
        return self.run_script(self.checkout / "scripts/install.py", *argv)

    def launcher(self, *argv: str) -> subprocess.CompletedProcess:
        return self.run_script(self.paths.launcher, *argv)

    def assertExit(self, expected: int, result: subprocess.CompletedProcess) -> None:
        self.assertEqual(result.returncode, expected, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}")

    def commit_change(self, relative: str, text: str) -> str:
        (self.checkout / relative).write_text(text)
        git(self.checkout, "commit", "--quiet", "-am", f"test: change {relative}")
        return git(self.checkout, "rev-parse", "HEAD")


class FreshInstallTest(Bootstrap):
    def test_a_fresh_install_exports_the_commit_and_places_the_launcher_and_links(self):
        self.assertExit(0, self.bootstrap("install"))

        version = self.paths.version(self.sha)
        self.assertEqual(os.readlink(self.paths.cli), str(version))
        self.assertEqual(os.readlink(self.paths.current), str(version))
        launcher = os.lstat(self.paths.launcher)
        self.assertTrue(stat.S_ISREG(launcher.st_mode))
        self.assertEqual(stat.S_IMODE(launcher.st_mode), 0o555)
        self.assertEqual(self.paths.launcher.read_bytes(), (self.checkout / "scripts/agent-suite").read_bytes())
        skill = self.home / ".codex/skills/architecture"
        self.assertEqual(os.readlink(skill), str(self.paths.active_link("codex") / "platforms/codex/skills/architecture"))
        self.assertEqual(os.path.realpath(skill), str(version / "skills/architecture"))
        manifest = install_state.read_manifest(self.paths)
        self.assertEqual(manifest.current, self.sha)
        self.assertEqual(manifest.versions[self.sha].provenance, "local")
        self.assertEqual(manifest.versions[self.sha].digest, ib.tree_digest(version))
        self.assertEqual(set(manifest.harnesses), {"claude", "codex", "antigravity"})

    def test_the_installation_works_after_the_checkout_and_cache_are_removed(self):
        self.assertExit(0, self.bootstrap("install"))
        shutil.rmtree(self.checkout)
        shutil.rmtree(self.paths.cache, ignore_errors=True)

        self.assertExit(0, self.launcher("check"))
        status = self.launcher("status", "--json")
        self.assertExit(0, status)
        report = json.loads(status.stdout)
        self.assertEqual(report["revision"]["installer"], self.sha)
        self.assertEqual(report["revision"]["actual"], self.sha)
        os.unlink(self.home / ".codex/skills/architecture")
        self.assertExit(1, self.launcher("check"))
        self.assertExit(0, self.launcher("repair"))
        self.assertExit(0, self.launcher("check"))
        self.assertTrue((self.home / ".claude/skills/architecture/SKILL.md").is_file())

    def test_the_launcher_keeps_working_when_current_is_removed(self):
        self.assertExit(0, self.bootstrap("install"))
        os.unlink(self.paths.current)
        self.assertExit(1, self.launcher("check"))
        self.assertExit(0, self.launcher("repair"))
        self.assertEqual(os.readlink(self.paths.current), str(self.paths.version(self.sha)))

    def test_a_repeated_bootstrap_changes_nothing(self):
        self.assertExit(0, self.bootstrap("install"))
        before = install_state.read_manifest(self.paths)
        result = self.bootstrap("install", "--json")
        self.assertExit(0, result)
        self.assertEqual(json.loads(result.stdout)["actions"], [])
        self.assertEqual(install_state.read_manifest(self.paths), before)

    def test_a_selected_harness_installs_alone(self):
        self.assertExit(0, self.bootstrap("install", "--harness", "codex"))
        self.assertEqual(set(install_state.read_manifest(self.paths).harnesses), {"codex"})
        self.assertFalse(os.path.lexists(self.home / ".claude"))

    def test_a_dry_run_materializes_the_version_but_activates_nothing(self):
        result = self.bootstrap("install", "--dry-run", "--json")
        self.assertExit(0, result)
        self.assertTrue(json.loads(result.stdout)["actions"])
        self.assertTrue(self.paths.version(self.sha).is_dir())
        for path in (self.paths.cli, self.paths.launcher, self.paths.current, self.paths.manifest,
                     self.paths.lock, self.home / ".codex"):
            self.assertFalse(os.path.lexists(path), path)

    def test_status_from_a_checkout_uses_the_installed_cli(self):
        self.assertExit(0, self.bootstrap("install"))
        result = self.bootstrap("status", "--json")
        self.assertExit(0, result)
        self.assertEqual(json.loads(result.stdout)["revision"]["installer"], self.sha)


class ExportTest(Bootstrap):
    def test_the_export_holds_runtime_inputs_only(self):
        self.assertExit(0, self.bootstrap("install"))
        version = self.paths.version(self.sha)
        self.assertEqual(sorted(p.name for p in version.iterdir()),
                         ["LICENSE", "NOTICE", "install-meta.json", "platforms", "scripts", "skills"])
        scripts = sorted(p.name for p in (version / "scripts").iterdir())
        self.assertIn("install_bootstrap.py", scripts)
        self.assertIn("agent-suite", scripts)
        self.assertFalse([name for name in scripts if name.startswith("test_") or name.startswith("eval")])
        self.assertTrue(os.access(version / "platforms/antigravity/hooks/guard.py", os.X_OK))

    def test_internal_links_are_kept_as_links_that_resolve_inside_the_version(self):
        self.assertExit(0, self.bootstrap("install", "--dry-run"))
        version = self.paths.version(self.sha)
        link = version / "platforms/codex/skills/architecture"
        self.assertEqual(os.readlink(link), "../../../skills/architecture")
        self.assertEqual(os.path.realpath(link), str(version / "skills/architecture"))

    def test_uncommitted_work_is_never_installed(self):
        skill = self.checkout / "skills/architecture/SKILL.md"
        committed = skill.read_bytes()
        skill.write_text("uncommitted edit\n")
        (self.checkout / "skills/architecture/private-notes.md").write_text("synthetic private note\n")
        (self.checkout / ".env").write_text("SYNTHETIC=1\n")

        result = self.bootstrap("install")
        self.assertExit(0, result)
        self.assertIn("uncommitted changes in the checkout are not installed", result.stderr)
        version = self.paths.version(self.sha)
        self.assertEqual((version / "skills/architecture/SKILL.md").read_bytes(), committed)
        self.assertFalse(os.path.lexists(version / "skills/architecture/private-notes.md"))
        self.assertFalse(os.path.lexists(version / ".env"))

    def test_an_explicit_revision_installs_that_commit(self):
        newer = self.commit_change("skills/architecture/SKILL.md", "newer\n")
        self.assertExit(0, self.bootstrap("install", "--revision", self.sha))
        self.assertEqual(install_state.read_manifest(self.paths).current, self.sha)
        self.assertFalse(self.paths.version(newer).exists())

    def test_an_unknown_revision_is_refused_before_anything_is_written(self):
        self.assertExit(2, self.bootstrap("install", "--revision", "no-such-branch"))
        self.assertFalse(self.paths.data.exists())

    def test_a_link_leaving_the_export_is_refused(self):
        os.symlink("../../../../outside", self.checkout / "platforms/codex/skills/escape")
        git(self.checkout, "add", "platforms/codex/skills/escape")
        git(self.checkout, "commit", "--quiet", "-m", "test: escaping link")
        self.assertExit(1, self.bootstrap("install"))
        self.assertFalse(self.paths.data.exists())
        self.assertFalse(os.path.lexists(self.paths.launcher))


class SealingTest(Bootstrap):
    @unittest.skipIf(AS_ROOT, "root ignores file permissions")
    def test_a_version_is_sealed_against_writes(self):
        self.assertExit(0, self.bootstrap("install"))
        version = self.paths.version(self.sha)
        with self.assertRaises(PermissionError):
            (version / "skills/new-file").write_text("x")
        with self.assertRaises(PermissionError):
            (version / "skills/architecture/SKILL.md").write_text("x")
        with self.assertRaises(PermissionError):
            os.rename(version / "skills/architecture", version / "skills/renamed")

    def test_running_the_cli_and_antigravity_hooks_writes_nothing_into_the_version(self):
        self.assertExit(0, self.bootstrap("install"))
        version = self.paths.version(self.sha)
        digest = ib.tree_digest(version)
        self.assertExit(0, self.launcher("status"))
        self.assertExit(0, self.launcher("repair"))
        hook = subprocess.run([sys.executable, "./hooks/guard.py", "secrets"], cwd=self.home / ".gemini/config",
                              input=json.dumps({"tool_input": {"file_path": "README.md"}}),
                              capture_output=True, text=True, check=False, env=self.environ)
        self.assertEqual(hook.returncode, 0, hook.stderr)
        self.assertEqual(ib.tree_digest(version), digest)
        self.assertEqual(list(version.rglob("__pycache__")), [])

    def test_a_changed_version_directory_is_refused_and_left_alone(self):
        self.assertExit(0, self.bootstrap("install", "--dry-run"))
        version = self.paths.version(self.sha)
        skill = version / "skills/architecture/SKILL.md"
        os.chmod(skill.parent, 0o700)
        os.chmod(skill, 0o600)
        skill.write_text("tampered\n")

        self.assertExit(1, self.bootstrap("install"))
        self.assertEqual(skill.read_text(), "tampered\n")
        self.assertFalse(os.path.lexists(self.paths.cli))
        self.assertFalse(os.path.lexists(self.paths.launcher))

    def test_the_tree_digest_matches_the_git_listing(self):
        self.assertExit(0, self.bootstrap("install", "--dry-run"))
        entries = ib.runtime_tree(self.checkout, self.sha)
        self.assertEqual(ib.tree_digest(self.paths.version(self.sha)), ib.listing_digest(entries))


class EntryPointTest(Bootstrap):
    def test_a_foreign_launcher_blocks_before_anything_is_written(self):
        self.paths.launcher.parent.mkdir(parents=True)
        self.paths.launcher.write_text("#!/bin/sh\necho personal\n")
        self.assertExit(1, self.bootstrap("install"))
        self.assertEqual(self.paths.launcher.read_text(), "#!/bin/sh\necho personal\n")
        self.assertFalse(self.paths.data.exists())

    def test_a_cli_link_outside_the_version_store_blocks(self):
        self.paths.data.mkdir(parents=True)
        os.symlink(str(self.root), self.paths.cli)
        self.assertExit(1, self.bootstrap("install"))
        self.assertEqual(os.readlink(self.paths.cli), str(self.root))

    def test_a_newer_commit_promotes_the_cli_after_it_installs(self):
        self.assertExit(0, self.bootstrap("install"))
        newer = self.commit_change("skills/architecture/SKILL.md", "newer\n")
        self.assertExit(0, self.bootstrap("install"))
        self.assertEqual(os.readlink(self.paths.cli), str(self.paths.version(newer)))
        self.assertEqual(install_state.read_manifest(self.paths).current, newer)
        self.assertTrue(self.paths.version(self.sha).is_dir())
        self.assertEqual((self.home / ".claude/skills/architecture/SKILL.md").read_text(), "newer\n")

    def test_a_failed_install_keeps_the_previous_cli(self):
        self.assertExit(0, self.bootstrap("install"))
        newer = self.commit_change("skills/architecture/SKILL.md", "newer\n")
        (self.home / ".codex/AGENTS.md").unlink()
        (self.home / ".codex/AGENTS.md").write_text("personal\n")  # a real file at a required path
        self.assertExit(1, self.bootstrap("install"))
        self.assertEqual(os.readlink(self.paths.cli), str(self.paths.version(self.sha)))
        self.assertTrue(self.paths.version(newer).is_dir())

    def test_the_launcher_without_an_installed_cli_explains_how_to_install(self):
        launcher = self.checkout / "scripts/agent-suite"
        result = self.run_script(launcher, "status")
        self.assertExit(2, result)
        self.assertIn("python3 scripts/install.py install", result.stderr)


class StateCompatibilityTest(Bootstrap):
    def test_a_state_schema_outside_the_supported_range_is_refused_before_writing(self):
        self.paths.state.mkdir(parents=True)
        self.paths.manifest.write_text(json.dumps({"schema_version": 99}))
        result = self.bootstrap("install")
        self.assertExit(2, result)
        self.assertIn("outside the range", result.stderr)
        self.assertFalse(self.paths.data.exists())

    def test_install_meta_covers_this_installers_state_schema(self):
        meta = ib.read_install_meta(REPOSITORY)
        self.assertTrue(meta.supports(install_state.STATE_SCHEMA_VERSION))

    def test_install_meta_must_hold_exactly_the_schema_range(self):
        for raw in (b"{}", b'{"min_state_schema": 2, "max_state_schema": 1}',
                    b'{"min_state_schema": 1, "max_state_schema": 1, "extra": 0}', b"not json"):
            with self.subTest(raw=raw), self.assertRaises(ib.BootstrapError):
                ib.parse_install_meta(raw, "install-meta.json")


class RuntimeInputTest(unittest.TestCase):
    def test_runtime_inputs_are_skills_platforms_and_installer_files(self):
        cases = {
            "skills/architecture/SKILL.md": True,
            "platforms/codex/skills/architecture": True,
            "scripts/install.py": True,
            "scripts/install_bootstrap.py": True,
            "scripts/agent-suite": True,
            "install-meta.json": True,
            "LICENSE": True,
            "scripts/test_install_bootstrap.py": False,
            "scripts/run-evals.py": False,
            "evals/routing.yaml": False,
            "docs/adr/0001-agents-earn-their-slot-by-capability.md": False,
            ".github/workflows/validate.yml": False,
            "README.md": False,
            "skills/synced/note.md": False,
            "skills/.trash/old/SKILL.md": False,
            "platforms/claude/.env": False,
            "skills/x/__pycache__/a.pyc": False,
        }
        for path, expected in cases.items():
            with self.subTest(path=path):
                self.assertEqual(ib.is_runtime_input(path), expected)


def literal_tree(cwd: Path, entries: list[tuple[str, str, str]]) -> str:
    """Write a tree object exactly as given, bypassing Git's path checks."""
    def key(entry: tuple[str, str, str]) -> bytes:
        return entry[1].encode() + (b"/" if entry[0] == "40000" else b"")
    raw = b"".join(m.encode() + b" " + n.encode() + b"\0" + bytes.fromhex(o) for m, n, o in sorted(entries, key=key))
    result = subprocess.run(["git", "-C", str(cwd), "hash-object", "-t", "tree", "--literally", "-w", "--stdin"],
                            input=raw, capture_output=True, check=True)
    return result.stdout.decode().strip()


def tree_entries(cwd: Path, tree: str) -> list[tuple[str, str, str]]:
    listing = git(cwd, "ls-tree", tree)
    entries = []
    for line in listing.splitlines():
        header, name = line.split("\t", 1)
        mode, _, oid = header.split(" ")
        entries.append(("40000" if mode == "040000" else mode, name, oid))
    return entries


class HostileCommitTest(Bootstrap):
    """Commits crafted with Git plumbing must never write outside the staging directory."""

    def commit_tree(self, top: str) -> str:
        sha = git(self.checkout, "commit-tree", top, "-p", "HEAD", "-m", "test: hostile tree")
        git(self.checkout, "update-ref", "HEAD", sha)  # a checkout could not even hold these paths
        return sha

    def with_skills_entry(self, entry: tuple[str, str, str]) -> str:
        top = tree_entries(self.checkout, "HEAD^{tree}")
        skills = next(oid for mode, name, oid in top if name == "skills")
        new_skills = literal_tree(self.checkout, [*tree_entries(self.checkout, skills), entry])
        return literal_tree(self.checkout, [e if e[1] != "skills" else ("40000", "skills", new_skills) for e in top])

    def assertNothingEscaped(self) -> None:
        self.assertEqual([p for p in self.root.rglob("PWNED")], [])

    def test_a_literal_dot_dot_tree_is_refused_before_anything_is_written(self):
        blob = git(self.checkout, "hash-object", "-w", "/dev/null")  # the empty blob
        tree = literal_tree(self.checkout, [("100644", "PWNED", blob)])
        for _ in range(6):
            tree = literal_tree(self.checkout, [("40000", "..", tree)])
        self.commit_tree(self.with_skills_entry(("40000", "..", tree)))
        result = self.bootstrap("install")
        self.assertExit(1, result)
        self.assertNothingEscaped()
        self.assertFalse(os.path.lexists(self.paths.cli))
        self.assertFalse(self.paths.versions.exists() and any(self.paths.versions.iterdir()))

    def test_a_dot_git_component_is_refused(self):
        blob = git(self.checkout, "hash-object", "-w", "/dev/null")
        tree = literal_tree(self.checkout, [("100644", "config", blob)])
        self.commit_tree(self.with_skills_entry(("40000", ".GIT", tree)))
        self.assertExit(1, self.bootstrap("install"))
        self.assertFalse(self.paths.versions.exists() and any(self.paths.versions.iterdir()))

    def test_paths_that_collide_when_case_is_folded_are_refused(self):
        # Built with plumbing: a case-insensitive file system (macOS) cannot hold both names.
        (self.root / "link-text").write_text("architecture")
        (self.root / "skill-text").write_text("x\n")
        target = git(self.checkout, "hash-object", "-w", str(self.root / "link-text"))
        skill = git(self.checkout, "hash-object", "-w", str(self.root / "skill-text"))
        collide = literal_tree(self.checkout, [("100644", "SKILL.md", skill)])
        top = tree_entries(self.checkout, "HEAD^{tree}")
        skills = next(oid for mode, name, oid in top if name == "skills")
        entries = [*tree_entries(self.checkout, skills), ("120000", "Collide", target), ("40000", "collide", collide)]
        new_skills = literal_tree(self.checkout, entries)
        self.commit_tree(literal_tree(self.checkout, [e if e[1] != "skills" else ("40000", "skills", new_skills)
                                                      for e in top]))
        result = self.bootstrap("install")
        self.assertExit(1, result)
        self.assertIn("case", result.stderr)
        self.assertFalse(os.path.lexists(self.paths.cli))

    def test_a_link_chain_that_escapes_physically_is_refused(self):
        skills = self.checkout / "platforms/codex/skills"
        os.symlink("..", skills / "s1")
        for index in range(2, 7):
            os.symlink(f"s{index - 1}/..", skills / f"s{index}")
        os.symlink("s6/../architecture", skills / "evil")
        git(self.checkout, "add", "platforms/codex/skills")
        git(self.checkout, "commit", "--quiet", "-m", "test: link chain")
        result = self.bootstrap("install")
        self.assertExit(1, result)
        self.assertIn("link", result.stderr)
        self.assertFalse(self.paths.version(git(self.checkout, "rev-parse", "HEAD")).exists())

    def test_a_replaced_commit_exports_the_original_content(self):
        original = (self.checkout / "skills/architecture/SKILL.md").read_bytes()
        other = self.commit_change("skills/architecture/SKILL.md", "replacement\n")
        git(self.checkout, "reset", "--quiet", "--hard", self.sha)
        git(self.checkout, "replace", self.sha, other)
        self.assertExit(0, self.bootstrap("install", "--dry-run"))
        self.assertEqual((self.paths.version(self.sha) / "skills/architecture/SKILL.md").read_bytes(), original)

    def test_the_checkouts_fsmonitor_hook_never_runs(self):
        marker = self.root / "fsmonitor-ran"
        hook = self.root / "fsmonitor.sh"
        hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
        hook.chmod(0o755)
        git(self.checkout, "config", "core.fsmonitor", str(hook))
        self.assertExit(0, self.bootstrap("install", "--dry-run"))
        self.assertFalse(marker.exists())


class ArgumentTest(Bootstrap):
    def test_an_abbreviated_option_is_a_usage_error_that_writes_nothing(self):
        result = self.bootstrap("install", "--dry")
        self.assertExit(2, result)
        self.assertFalse(self.paths.data.exists())
        self.assertFalse(os.path.lexists(self.paths.launcher))

    def test_the_cli_is_promoted_only_when_the_new_version_became_current(self):
        self.assertExit(0, self.bootstrap("install"))
        newer = self.commit_change("skills/architecture/SKILL.md", "newer\n")
        original = ib.run_version
        ib.run_version = lambda root, argv, environ, handoff=None: 0  # succeeds without activating anything
        self.addCleanup(setattr, ib, "run_version", original)
        code = ib.bootstrap(["install"], self.environ, self.paths, self.checkout)
        self.assertEqual(code, 0)
        self.assertEqual(os.readlink(self.paths.cli), str(self.paths.version(self.sha)))
        self.assertTrue(self.paths.version(newer).is_dir())

    def test_a_storage_error_while_exporting_is_a_clean_exit_2(self):
        from unittest import mock
        with mock.patch.object(ib, "materialize", side_effect=OSError(28, "No space left on device")):
            code = ib.main(["install"], self.environ, code_root=self.checkout)
        self.assertEqual(code, 2)
        self.assertFalse(os.path.lexists(self.paths.cli))

    def test_the_launcher_ignores_python_environment_variables(self):
        self.assertExit(0, self.bootstrap("install"))
        shadow = self.root / "shadow"
        shadow.mkdir()
        (shadow / "argparse.py").write_text("raise SystemExit(97)\n")
        result = self.run_script(self.paths.launcher, "status", environ={**self.environ, "PYTHONPATH": str(shadow)})
        self.assertExit(0, result)


class HandoverTest(Bootstrap):
    def crash_upgrade(self) -> str:
        """Install this commit, then leave a newer version's upgrade interrupted with its journal."""
        from unittest import mock
        import install_cli
        import install_transaction as it

        self.assertExit(0, self.bootstrap("install"))
        newer = self.commit_change("skills/architecture/SKILL.md", "newer\n")
        digest = ib.materialize(self.paths, self.checkout, newer)
        ib._record_export(self.paths, newer, digest)  # as the bootstrap does before running the version

        def crash(stage: str) -> None:
            if stage == "apply:0:after":
                raise KeyboardInterrupt(stage)
        with mock.patch.object(it, "_checkpoint", crash), self.assertRaises(KeyboardInterrupt):
            install_cli.run(["install"], environ=self.environ, version=install_cli.MaterializedVersion(newer, "local", digest),
                            writer=it.Writer(newer, digest))
        self.assertEqual(os.readlink(self.paths.current), str(self.paths.version(newer)))
        self.assertEqual(os.readlink(self.paths.cli), str(self.paths.version(self.sha)))
        return newer

    def test_the_installed_cli_sends_recovery_to_the_journals_writer(self):
        self.crash_upgrade()
        check = self.launcher("check")
        self.assertExit(1, check)
        self.assertIn("agent-suite recover", check.stderr)
        result = self.launcher("repair")
        self.assertExit(0, result)
        self.assertIn("recovering the unfinished transaction", result.stderr)
        self.assertFalse(os.path.lexists(self.paths.journal))
        self.assertEqual(os.readlink(self.paths.current), str(self.paths.version(self.sha)))
        self.assertExit(0, self.launcher("check"))

    def test_the_checkout_sends_recovery_to_the_journals_writer(self):
        self.crash_upgrade()
        self.assertExit(0, self.bootstrap("repair"))
        self.assertFalse(os.path.lexists(self.paths.journal))

    def test_a_writer_that_no_longer_matches_its_digest_keeps_the_journal(self):
        newer = self.crash_upgrade()
        version = self.paths.version(newer)
        os.chmod(version, 0o700)
        (version / "NOTICE").chmod(0o600)
        (version / "NOTICE").write_text("changed\n")
        result = self.launcher("repair")
        self.assertExit(4, result)
        self.assertIn("journal is preserved", result.stderr)
        self.assertTrue(self.paths.journal.exists())

    def test_a_blocked_first_install_finishes_through_the_launcher(self):
        (self.home / ".codex").mkdir()
        (self.home / ".codex/AGENTS.md").write_text("personal\n")
        self.assertExit(1, self.bootstrap("install"))
        self.assertEqual(os.readlink(self.paths.cli), str(self.paths.version(self.sha)))
        (self.home / ".codex/AGENTS.md").unlink()
        self.assertExit(0, self.launcher("install"))
        self.assertEqual(install_state.read_manifest(self.paths).current, self.sha)


class OlderPythonTest(Bootstrap):
    @unittest.skipUnless(OLDER_PYTHON, "python3.11 is not installed")
    def test_older_interpreters_get_setup_instructions_and_exit_2(self):
        for script in (self.checkout / "scripts/install.py", self.checkout / "scripts/agent-suite"):
            with self.subTest(script=script.name):
                result = self.run_script(script, "install", python=OLDER_PYTHON)
                self.assertExit(2, result)
                self.assertIn("Python 3.12 or newer is required", result.stderr)
        self.assertFalse(self.paths.data.exists())


if __name__ == "__main__":
    unittest.main()
