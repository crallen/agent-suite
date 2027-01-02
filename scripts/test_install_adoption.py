#!/usr/bin/env python3
"""End-to-end legacy adoption through the installer commands.

    python3 scripts/test_install_adoption.py

Each test builds the layout the dotfiles repository left behind: a dotfiles
Git repository whose `claude/.claude`, `codex/.codex` and
`antigravity/.gemini/config` packages hold relative links into an
`agent-suite` checkout that is its own Git repository, stowed into a
disposable home through relative links as GNU Stow writes them, with the
machine-local Claude settings file in the package. Interruptions raise
`Crash`, a BaseException nothing catches, at a named transaction stage.
"""

from __future__ import annotations

import io
import json
import os
import shutil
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
import install_migration as im  # noqa: E402
import install_plan as ip  # noqa: E402
import install_state  # noqa: E402
import install_transaction as it  # noqa: E402
from test_install_harnesses import SETTINGS_EXAMPLE, make_suite, write  # noqa: E402

SHA = "a1" * 20
WRITER = it.Writer(revision="c" * 40, tree_digest="sha256:" + "d" * 64)
PRIVATE = "synthetic-private-value-0123"
# Personal settings holding every suite requirement, plus a private value no output may show.
SETTINGS = json.dumps({**SETTINGS_EXAMPLE, "permissions": {**SETTINGS_EXAMPLE["permissions"], "allow": [PRIVATE]},
                       "effortLevel": "low"}).encode()
GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.com",
}

# Package links the dotfiles repository tracks, relative to the dotfiles root.
PACKAGE_LINKS = {
    "claude/.claude/CLAUDE.md": "../../agent-suite/platforms/claude/CLAUDE.md",
    "claude/.claude/agents": "../../agent-suite/platforms/claude/agents",
    "claude/.claude/skills": "../../agent-suite/skills",
    "codex/.codex/AGENTS.md": "../../agent-suite/platforms/codex/AGENTS.md",
    "codex/.codex/skills/alpha": "../../../agent-suite/platforms/codex/skills/alpha",
    "antigravity/.gemini/config/AGENTS.md": "../../../agent-suite/platforms/antigravity/AGENTS.md",
    "antigravity/.gemini/config/hooks": "../../../agent-suite/platforms/antigravity/hooks",
    "antigravity/.gemini/config/hooks.json": "../../../agent-suite/platforms/antigravity/hooks.json",
    "antigravity/.gemini/config/skills": "../../../agent-suite/platforms/antigravity/skills",
}
# What Stow wrote into the home directory, where the harness roots were already real.
HOME_LINKS = {
    ".claude/CLAUDE.md": "../dotfiles/claude/.claude/CLAUDE.md",
    ".claude/agents": "../dotfiles/claude/.claude/agents",
    ".claude/skills": "../dotfiles/claude/.claude/skills",
    ".claude/output-styles": "../dotfiles/claude/.claude/output-styles",
    ".claude/settings.json": "../dotfiles/claude/.claude/settings.json",
    ".codex/AGENTS.md": "../dotfiles/codex/.codex/AGENTS.md",
    ".codex/skills/alpha": "../../dotfiles/codex/.codex/skills/alpha",
    ".gemini/config/AGENTS.md": "../../dotfiles/antigravity/.gemini/config/AGENTS.md",
    ".gemini/config/hooks": "../../dotfiles/antigravity/.gemini/config/hooks",
    ".gemini/config/hooks.json": "../../dotfiles/antigravity/.gemini/config/hooks.json",
    ".gemini/config/skills": "../../dotfiles/antigravity/.gemini/config/skills",
}
SUITE_LINKS = tuple(rel for rel in HOME_LINKS if rel not in (".claude/output-styles", ".claude/settings.json"))
SETTINGS_STAGES = ("settings:before", "settings:after", "settings:retire:before", "settings:retire:after",
                   "commit:before-manifest")


class Crash(BaseException):
    pass


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
                          env={**os.environ, **GIT_ENV}).stdout


def link(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(text)


def snapshot(root: Path, skip: tuple[Path, ...] = ()) -> dict[str, tuple]:
    """Every path under `root` with its type, link text or bytes and mode, never following links."""
    found = {}
    for directory, names, files in os.walk(root):
        names[:] = [n for n in names if Path(directory, n) not in skip]
        for name in names + files:
            path = Path(directory) / name
            if path in skip:
                continue
            mode = os.lstat(path).st_mode
            if stat.S_ISLNK(mode):
                found[str(path)] = ("link", os.readlink(path))
            elif stat.S_ISDIR(mode):
                found[str(path)] = ("dir", stat.S_IMODE(mode))
            else:
                found[str(path)] = ("file", path.read_bytes(), stat.S_IMODE(mode))
    return found


class Sandbox(unittest.TestCase):
    """A disposable home stowed from a legacy dotfiles checkout, and a materialized suite version."""

    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(os.path.realpath(scratch.name))
        self.home = self.root / "home"
        self.home.mkdir()
        self.environ = {"HOME": str(self.home)}
        self.paths = install_state.resolve_paths(self.environ)
        make_suite(self.paths.version(SHA))
        self.dotfiles = self.home / "dotfiles"
        self.checkout = self.dotfiles / "agent-suite"
        self.package_settings = self.dotfiles / "claude/.claude/settings.json"
        self.live_settings = self.home / ".claude/settings.json"
        self.legacy()

    def legacy(self) -> None:
        make_suite(self.checkout)
        git(self.checkout, "init", "-q")
        git(self.checkout, "add", "-A")
        git(self.checkout, "commit", "-q", "-m", "suite")
        for rel, text in PACKAGE_LINKS.items():
            link(self.dotfiles / rel, text)
        write(self.dotfiles / "claude/.claude/output-styles/eli5.md", "personal style\n")
        self.package_settings.write_bytes(SETTINGS)
        os.chmod(self.package_settings, 0o644)
        write(self.dotfiles / ".gitignore", "/agent-suite/\nclaude/.claude/settings.json\n")
        git(self.dotfiles, "init", "-q")
        git(self.dotfiles, "add", "-A")
        git(self.dotfiles, "commit", "-q", "-m", "dotfiles")
        for rel, text in HOME_LINKS.items():
            link(self.home / rel, text)
        write(self.home / ".claude/history.jsonl", "personal history\n")
        (self.home / ".codex/skills/.system").mkdir()
        write(self.home / ".codex/config.toml", "personal = true\n")
        write(self.home / ".gemini/config/config.json", "{}")

    # ------------------------------------------------------------ running

    def cli(self, *argv: str, dotfiles: bool = True) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        version = install.MaterializedVersion(SHA, "local", ib.tree_digest(self.paths.version(SHA)))
        extra = ["--dotfiles-root", str(self.dotfiles)] if dotfiles and argv[0] in (
            "install", "repair", "check", "status") else []
        code = install.run([*argv, *extra], environ=self.environ, version=version, writer=WRITER,
                           stdout=out, stderr=err, services=self.offline())
        return code, out.getvalue(), err.getvalue()

    def cli_json(self, *argv: str, **kwargs) -> tuple[int, dict]:
        code, out, err = self.cli(*argv, "--json", **kwargs)
        report = json.loads(out)
        self.assertEqual(report["exit_code"], code, err)
        return code, report

    def offline(self) -> install.Services:
        def unexpected(*args, **kwargs):
            raise AssertionError("adoption must not reach upstream or run another installer")
        return install.Services(revision_store=unexpected, run_installer=unexpected)

    def crash_at(self, stage: str, *argv: str) -> None:
        def checkpoint(reached: str) -> None:
            if reached == stage:
                raise Crash(stage)
        with mock.patch.object(it, "_checkpoint", checkpoint), self.assertRaises(Crash):
            self.cli(*argv)

    def stages(self, *argv: str) -> list[str]:
        seen: list[str] = []
        with mock.patch.object(it, "_checkpoint", seen.append):
            self.assertExit(0, self.cli(*argv))
        return seen

    # ------------------------------------------------------------ observing

    def world(self) -> dict[str, tuple]:
        """The home, the dotfiles checkout and the legacy checkout, without installer storage."""
        storage = (self.paths.data_home, self.paths.state_home, self.paths.cache_home, self.home / ".local")
        return snapshot(self.home, skip=storage)

    def legacy_checkout(self) -> dict[str, tuple]:
        return snapshot(self.checkout)

    def active(self, harness: str, rel: str) -> str:
        return str(self.paths.active_link(harness) / rel)

    def backups(self) -> list[Path]:
        if not self.paths.backups.exists():
            return []
        return sorted(p for p in self.paths.backups.rglob("settings.json"))

    def assertExit(self, expected: int, result: tuple) -> None:
        self.assertEqual(result[0], expected, result[1:])

    def assertPrivate(self, path: Path, payload: bytes = SETTINGS) -> None:
        status = os.lstat(path)
        self.assertTrue(stat.S_ISREG(status.st_mode), path)
        self.assertEqual(stat.S_IMODE(status.st_mode), 0o600, path)
        self.assertEqual(path.read_bytes(), payload)

    def assertAdopted(self) -> None:
        """Every selected entry now resolves through the suite's activation path."""
        self.assertEqual(os.readlink(self.home / ".claude/CLAUDE.md"),
                         self.active("claude", "platforms/claude/CLAUDE.md"))
        for name in ("alpha", "beta"):
            self.assertEqual(os.readlink(self.home / ".claude/skills" / name), self.active("claude", f"skills/{name}"))
        self.assertEqual(os.readlink(self.home / ".claude/agents/code-reviewer.md"),
                         self.active("claude", "platforms/claude/agents/code-reviewer.md"))
        self.assertEqual(os.readlink(self.home / ".codex/skills/alpha"),
                         self.active("codex", "platforms/codex/skills/alpha"))
        self.assertEqual(os.readlink(self.home / ".gemini/config/hooks"),
                         self.active("antigravity", "platforms/antigravity/hooks"))
        for rel in (".claude/skills", ".claude/agents"):
            self.assertFalse(os.path.islink(self.home / rel), rel)

    def assertNoPrivateText(self, *texts: str) -> None:
        for text in texts:
            self.assertNotIn(PRIVATE, text)
        for path in (self.paths.journal, self.paths.manifest):
            if path.exists():
                self.assertNotIn(PRIVATE, path.read_text())


# ---------------------------------------------------------------- preview and adoption


class PreviewTest(Sandbox):
    def test_a_dry_run_previews_every_adoption_and_the_settings_migration_without_writing(self):
        before = self.world()
        code, report = self.cli_json("install", "--dry-run")
        self.assertEqual(code, 0, report["errors"])
        kinds = {a["path"]: a["kind"] for a in report["actions"]}
        for rel in SUITE_LINKS:
            expected = ip.ADOPT_DIRECTORY if rel in (".claude/skills", ".claude/agents") else ip.ADOPT
            self.assertEqual(kinds[str(self.home / rel)], expected, rel)
        self.assertEqual(kinds[str(self.home / ".claude/skills/alpha")], ip.CREATE_LINK)
        self.assertNotIn(str(self.home / ".claude/output-styles"), kinds)
        self.assertEqual(report["migration"]["settings"]["prior"], "link")
        self.assertEqual(report["migration"]["states"],
                         {"claude": im.COMPLETE, "codex": im.COMPLETE, "antigravity": im.COMPLETE})
        self.assertEqual(self.world(), before)
        self.assertFalse(self.paths.manifest.exists())

    def test_the_normal_install_output_lists_the_adoptions_and_their_evidence(self):
        code, out, err = self.cli("install")
        self.assertEqual(code, 0, err)
        self.assertIn(f"adopt codex {self.home}/.codex/AGENTS.md (legacy link ../dotfiles/codex/.codex/AGENTS.md",
                      out)
        self.assertIn(f"adopt-directory claude {self.home}/.claude/skills", out)
        self.assertIn(f"adopted {len(SUITE_LINKS)} legacy entries verified through {self.dotfiles}", out)
        self.assertNoPrivateText(out, err)

    def test_without_the_dotfiles_root_legacy_links_are_conflicts_and_nothing_changes(self):
        before = self.world()
        code, report = self.cli_json("install", dotfiles=False)
        self.assertEqual(code, 1)
        self.assertIn(ip.UNKNOWN_LINK, {c["kind"] for c in report["conflicts"]})
        self.assertEqual(self.world(), before)

    def test_status_and_check_report_recognition_and_change_nothing(self):
        before = self.world()
        code, report = self.cli_json("status")
        self.assertEqual(code, 0)
        self.assertEqual(report["migration"]["settings"]["package"], str(self.package_settings))
        self.assertFalse(report["migration"]["blocked"])
        write(self.checkout / "skills/synced/notes.md", "runtime\n")
        code, report = self.cli_json("check", "--harness", "claude")
        self.assertEqual(code, 1)
        self.assertEqual([b["kind"] for b in report["migration"]["blockers"]], [im.UNMANAGED_CHILDREN])
        before[str(self.checkout / "skills/synced")] = ("dir", 0o755)
        self.assertEqual(self.world().keys() - before.keys(), {str(self.checkout / "skills/synced/notes.md")})


class AdoptionTest(Sandbox):
    def test_a_complete_legacy_layout_is_adopted_and_checks_healthy(self):
        checkout = self.legacy_checkout()
        code, out, err = self.cli("install")
        self.assertEqual(code, 0, err)
        self.assertAdopted()
        self.assertEqual(os.readlink(self.home / ".claude/output-styles"), HOME_LINKS[".claude/output-styles"])
        self.assertEqual((self.home / ".claude/history.jsonl").read_text(), "personal history\n")
        self.assertTrue((self.home / ".codex/skills/.system").is_dir())
        self.assertEqual((self.home / ".codex/config.toml").read_text(), "personal = true\n")
        manifest = install_state.read_manifest(self.paths)
        origins = {str(Path(e.destination).relative_to(self.home)): e.origin for e in manifest.entries}
        for rel in SUITE_LINKS:
            self.assertEqual(origins[rel], "adopted", rel)
        self.assertEqual(origins[".claude/skills/alpha"], "created")
        self.assertEqual(self.legacy_checkout(), checkout)  # local work is never written
        self.assertEqual(git(self.dotfiles, "status", "--porcelain"), "")
        self.assertExit(0, self.cli("check"))
        self.assertNoPrivateText(out, err)

    def test_repeated_adoption_changes_nothing_and_keeps_the_single_backup(self):
        self.assertExit(0, self.cli("install"))
        before = self.world()
        code, report = self.cli_json("install")
        self.assertEqual(code, 0, report["errors"])
        self.assertEqual(report["actions"], [])
        self.assertIsNone(report["migration"]["settings"])
        self.assertEqual(self.world(), before)
        self.assertEqual(len(self.backups()), 1)
        self.assertExit(0, self.cli("prune"))
        self.assertEqual(len(self.backups()), 1)

    def test_a_partial_layout_adopts_what_remains_and_creates_the_rest(self):
        os.unlink(self.home / ".gemini/config/skills")
        os.unlink(self.home / ".codex/skills/alpha")
        self.assertExit(0, self.cli("install"))
        self.assertAdopted()

    def test_a_proven_stale_codex_link_is_removed_and_personal_skills_stay(self):
        link(self.dotfiles / "codex/.codex/skills/retired", "../../../agent-suite/platforms/codex/skills/retired")
        link(self.home / ".codex/skills/retired", "../../dotfiles/codex/.codex/skills/retired")
        write(self.root / "mine/SKILL.md", "personal\n")
        link(self.home / ".codex/skills/mine", str(self.root / "mine"))
        code, report = self.cli_json("install", "--harness", "codex")
        self.assertEqual(code, 0, report["errors"])
        self.assertFalse(os.path.lexists(self.home / ".codex/skills/retired"))
        self.assertEqual(os.readlink(self.home / ".codex/skills/mine"), str(self.root / "mine"))
        self.assertTrue(os.path.islink(self.dotfiles / "codex/.codex/skills/retired"))

    def test_an_unproven_stale_link_into_the_dotfiles_root_is_a_conflict_left_in_place(self):
        link(self.dotfiles / "codex/.codex/skills/odd", "../../../elsewhere/odd")
        link(self.home / ".codex/skills/odd", "../../dotfiles/codex/.codex/skills/odd")
        before = self.world()
        code, report = self.cli_json("install", "--harness", "codex")
        self.assertEqual(code, 1)
        self.assertEqual([(c["kind"], c["path"]) for c in report["conflicts"]],
                         [(ip.LEGACY_LINK, str(self.home / ".codex/skills/odd"))])
        self.assertEqual(self.world(), before)


# ---------------------------------------------------------------- skipped transitions and blocked plans


class SkippedTransitionTest(Sandbox):
    def retire_packages(self) -> None:
        """The dotfiles revision that retired the submodule no longer tracks the package links."""
        for rel in PACKAGE_LINKS:
            os.unlink(self.dotfiles / rel)

    def test_dangling_claude_directories_stop_the_whole_plan_before_any_change(self):
        self.retire_packages()
        before = self.world()
        code, out, err = self.cli("install")
        self.assertEqual(code, 1)
        self.assertIn(f"to resolve {self.home}/.claude/skills: Relocate by hand", out)
        self.assertIn(str(self.checkout / "skills"), out)
        self.assertIn("no harness was changed", err)
        self.assertEqual(self.world(), before)
        self.assertFalse(self.paths.manifest.exists())

    def test_other_harnesses_adopt_dangling_links_and_unselected_ones_are_only_reported(self):
        self.retire_packages()
        code, report = self.cli_json("install", "--harness", "codex", "--harness", "antigravity")
        self.assertEqual(code, 0, report["errors"])
        self.assertEqual(os.readlink(self.home / ".codex/AGENTS.md"), self.active("codex", "platforms/codex/AGENTS.md"))
        self.assertEqual(os.readlink(self.home / ".gemini/config/skills"),
                         self.active("antigravity", "platforms/antigravity/skills"))
        dangling = {d["path"] for d in report["migration"]["unselected_dangling"]}
        self.assertEqual(dangling, {str(self.home / rel) for rel in
                                    (".claude/CLAUDE.md", ".claude/agents", ".claude/skills")})
        self.assertIn(install.LEGACY_DANGLING, {i["kind"] for i in report["issues"]})
        for rel in (".claude/CLAUDE.md", ".claude/agents", ".claude/skills", ".claude/settings.json"):
            self.assertEqual(os.readlink(self.home / rel), HOME_LINKS[rel])
        self.assertEqual(self.package_settings.read_bytes(), SETTINGS)


class BlockedPlanTest(Sandbox):
    def add_runtime_children(self) -> None:
        """What Claude wrote into the legacy skills directory: never committed, always personal."""
        write(self.checkout / "skills/synced/team-skill/SKILL.md", "synced\n")
        write(self.checkout / "skills/.trash/old/SKILL.md", "trashed\n")

    def test_unmanaged_claude_children_stop_every_selected_harness(self):
        self.add_runtime_children()
        before = self.world()
        code, report = self.cli_json("install", "--harness", "claude", "--harness", "codex")
        self.assertEqual(code, 1)
        self.assertEqual([(b["kind"], b["path"]) for b in report["conflicts"]],
                         [(im.UNMANAGED_CHILDREN, str(self.home / ".claude/skills"))])
        self.assertIn(".trash, synced", report["conflicts"][0]["detail"])
        self.assertIn("quit Claude", report["conflicts"][0]["instructions"])
        self.assertEqual(report["actions"], [])
        self.assertEqual(self.world(), before)
        self.assertFalse(self.paths.manifest.exists())

    def test_a_folded_root_is_refused_before_anything_below_it_is_read(self):
        shutil.rmtree(self.home / ".codex")
        write(self.dotfiles / "codex/.codex/auth.json", "synthetic-credential\n")
        link(self.home / ".codex", "dotfiles/codex/.codex")
        before = self.world()
        code, report = self.cli_json("install")
        self.assertEqual(code, 1)
        self.assertEqual([b["kind"] for b in report["conflicts"]], [im.FOLDED_ROOT])
        self.assertIn("replace only the link", report["conflicts"][0]["instructions"])
        self.assertEqual(self.world(), before)

    def test_manual_relocation_then_retry_keeps_writable_claude_data(self):
        self.add_runtime_children()
        self.assertExit(1, self.cli("install"))

        # The documented relocation: back up the personal children, move only the link aside,
        # create the real directory and restore the children there.
        aside = self.root / "aside"
        aside.mkdir()
        private_copy = aside / "backup"
        private_copy.mkdir()
        for name in ("synced", ".trash"):
            shutil.copytree(self.checkout / "skills" / name, private_copy / name, symlinks=True)
        os.rename(self.home / ".claude/skills", aside / "skills-link")
        (self.home / ".claude/skills").mkdir()
        for name in ("synced", ".trash"):
            shutil.copytree(private_copy / name, self.home / ".claude/skills" / name, symlinks=True)
        personal = snapshot(self.home / ".claude/skills")

        self.assertExit(0, self.cli("install", "--dry-run"))
        code, out, err = self.cli("install")
        self.assertEqual(code, 0, err)
        self.assertAdopted()
        now = snapshot(self.home / ".claude/skills")
        self.assertEqual({k: v for k, v in now.items() if k in personal}, personal)
        manifest = install_state.read_manifest(self.paths)
        recorded = {Path(e.destination) for e in manifest.entries}
        self.assertNotIn(self.home / ".claude/skills/synced", recorded)
        self.assertNotIn(self.home / ".claude/skills", recorded)  # a fresh mixed directory is never adopted

        write(self.home / ".claude/skills/synced/new/SKILL.md", "written by Claude\n")
        self.assertExit(0, self.cli("check"))
        self.assertExit(0, self.cli("prune"))
        self.assertExit(0, self.cli("uninstall", "--harness", "claude"))
        self.assertEqual((self.home / ".claude/skills/synced/new/SKILL.md").read_text(), "written by Claude\n")
        self.assertEqual((self.home / ".claude/skills/.trash/old/SKILL.md").read_text(), "trashed\n")
        self.assertFalse(os.path.lexists(self.home / ".claude/skills/alpha"))


# ---------------------------------------------------------------- settings


class SettingsMigrationTest(Sandbox):
    def absent_layout(self) -> None:
        """The destination is absent while the package file still exists."""
        os.unlink(self.live_settings)

    def layouts(self):
        for name in ("link", "absent"):
            with self.subTest(layout=name):
                self.setUp()
                if name == "absent":
                    self.absent_layout()
                yield name

    def test_package_settings_become_a_private_local_file_with_a_verified_backup(self):
        for _ in self.layouts():
            code, out, err = self.cli("install", "--harness", "claude")
            self.assertEqual(code, 0, err)
            self.assertPrivate(self.live_settings)
            self.assertFalse(os.path.lexists(self.package_settings))
            [backup] = self.backups()
            self.assertPrivate(backup)
            self.assertEqual(stat.S_IMODE(os.lstat(backup.parent).st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(os.lstat(self.paths.backups).st_mode), 0o700)
            self.assertIn(f"its backup is {backup}", out)
            self.assertNoPrivateText(out, err)
            self.assertEqual(git(self.dotfiles, "status", "--porcelain", "--ignored"), "!! agent-suite/\n")

    def test_defaults_are_never_seeded_over_an_existing_package_file(self):
        self.absent_layout()
        self.assertExit(0, self.cli("install", "--harness", "claude"))
        self.assertNotEqual(json.loads(self.live_settings.read_bytes()), SETTINGS_EXAMPLE)
        self.assertPrivate(self.live_settings)

    def test_gaps_in_migrated_settings_are_remediation_not_failure(self):
        self.package_settings.write_bytes(json.dumps({"permissions": {"allow": [PRIVATE]}}).encode())
        code, report = self.cli_json("install", "--harness", "claude")
        self.assertEqual(code, 0)
        [entry] = report["settings"]
        self.assertFalse(entry["seeded"])
        self.assertFalse(entry["healthy"])
        self.assertTrue(entry["remediation"])

    def test_an_absent_destination_is_never_given_settings_without_the_required_rules(self):
        # With nothing at the destination, a plain install would seed the deny rules; migrating a
        # package copy without them must not leave the machine less protected than that.
        self.absent_layout()
        gaps = json.dumps({"permissions": {"allow": [PRIVATE]}}).encode()
        self.package_settings.write_bytes(gaps)
        before = self.world()
        code, out, err = self.cli("install", "--harness", "claude")
        self.assertEqual(code, 1, err)
        self.assertIn(str(self.package_settings), err)
        self.assertIn("Read(./.env)", err)
        self.assertEqual(self.world(), before)
        self.assertEqual(self.package_settings.read_bytes(), gaps)
        self.assertNoPrivateText(out, err)
        self.assertEqual(self.cli("install", "--harness", "claude", "--dry-run")[0], 1)

    def test_a_hard_linked_package_file_is_never_migrated(self):
        # A package path hard-linked to another file would copy that file's contents into the
        # local settings and move the shared inode into the backups; refuse it before any write.
        private = self.home / "elsewhere.json"
        private.write_bytes(self.package_settings.read_bytes())
        self.package_settings.unlink()
        os.link(private, self.package_settings)
        before = self.world()
        for argv in (("install", "--harness", "claude", "--dry-run"), ("install", "--harness", "claude")):
            code, out, err = self.cli(*argv)
            self.assertEqual(code, 1, err)
            self.assertIn(str(self.package_settings), err)
            self.assertIn("hard link", err)
            self.assertNoPrivateText(out, err)
        self.assertEqual(self.world(), before)
        self.assertEqual(os.stat(private).st_nlink, 2)

    def test_the_json_report_names_the_backup_and_never_the_contents(self):
        code, out, err = self.cli("install", "--json")
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        [backup] = self.backups()
        self.assertEqual(report["migration"]["settings_backup"], str(backup))
        self.assertNoPrivateText(out, err)

    def test_an_interruption_at_every_stage_restores_the_prior_layout(self):
        stages = self.stages("install", "--harness", "claude")
        self.assertEqual([s for s in stages if s in SETTINGS_STAGES], list(SETTINGS_STAGES))
        for layout in ("link", "absent"):
            for stage in SETTINGS_STAGES:
                with self.subTest(layout=layout, stage=stage):
                    self.setUp()
                    if layout == "absent":
                        self.absent_layout()
                    before = self.world()
                    self.crash_at(stage, "install", "--harness", "claude")
                    self.assertNoPrivateText(self.paths.journal.read_text())
                    code, out, err = self.cli("recover")
                    self.assertEqual(code, 0, err)
                    self.assertIn("rolled back", out)
                    self.assertEqual(self.world(), before)
                    self.assertExit(0, self.cli("install", "--harness", "claude"))
                    self.assertPrivate(self.live_settings)
                    self.assertFalse(os.path.lexists(self.package_settings))

    def test_an_interruption_after_the_commit_point_keeps_the_migration(self):
        for _ in self.layouts():
            self.crash_at("commit:after-manifest", "install", "--harness", "claude")
            self.assertIn("had committed", self.cli("recover")[1])
            self.assertPrivate(self.live_settings)
            self.assertFalse(os.path.lexists(self.package_settings))
            self.assertEqual(len(self.backups()), 1)

    def test_a_package_edit_after_the_local_write_preserves_both_and_needs_manual_recovery(self):
        for _ in self.layouts():
            edited = b'{"edited": "package"}'

            def checkpoint(stage: str) -> None:
                if stage == "settings:after":
                    self.package_settings.write_bytes(edited)
            with mock.patch.object(it, "_checkpoint", checkpoint):
                code, out, err = self.cli("install", "--harness", "claude")
            self.assertEqual(code, 4, err)
            self.assertIn("both settings files are preserved", err)
            self.assertEqual(self.package_settings.read_bytes(), edited)
            self.assertPrivate(self.live_settings)
            self.assertTrue(self.paths.journal.exists())
            self.assertNoPrivateText(out, err)

    def test_a_package_edit_before_the_local_write_aborts_and_restores_everything(self):
        before = self.world()
        edited = b'{"edited": "before the write"}'

        def checkpoint(stage: str) -> None:
            if stage == "apply:0:before":
                self.package_settings.write_bytes(edited)
        with mock.patch.object(it, "_checkpoint", checkpoint):
            code, _, err = self.cli("install", "--harness", "claude")
        self.assertEqual(code, 3, err)
        self.assertIn("changed since planning", err)
        before[str(self.package_settings)] = ("file", edited, 0o644)
        self.assertEqual(self.world(), before)
        self.assertFalse(self.paths.journal.exists())

    def test_a_live_edit_after_the_write_is_never_rolled_back(self):
        for _ in self.layouts():
            edited = b'{"edited": "live"}'

            def checkpoint(stage: str) -> None:
                if stage == "settings:after":
                    self.live_settings.write_bytes(edited)
            with mock.patch.object(it, "_checkpoint", checkpoint):
                code, _, err = self.cli("install", "--harness", "claude")
            self.assertEqual(code, 4, err)
            self.assertEqual(self.live_settings.read_bytes(), edited)
            self.assertEqual(self.package_settings.read_bytes(), SETTINGS)
            self.assertTrue(self.paths.journal.exists())
            self.assertExit(4, self.cli("recover"))
            self.assertEqual(self.live_settings.read_bytes(), edited)

    def test_a_removed_package_copy_is_restored_from_the_backup_when_recovery_rolls_back(self):
        self.crash_at("settings:retire:after", "install", "--harness", "claude")
        self.assertFalse(os.path.lexists(self.package_settings))
        self.assertExit(0, self.cli("recover"))
        self.assertEqual(self.package_settings.read_bytes(), SETTINGS)
        self.assertEqual(stat.S_IMODE(os.lstat(self.package_settings).st_mode), 0o644)
        self.assertEqual(os.readlink(self.live_settings), HOME_LINKS[".claude/settings.json"])

    def test_a_local_settings_file_is_never_migrated(self):
        os.unlink(self.live_settings)
        self.live_settings.write_bytes(b'{"local": true}')
        code, report = self.cli_json("install", "--harness", "claude")
        self.assertEqual(code, 0, report["errors"])
        self.assertIsNone(report["migration"]["settings"])
        self.assertEqual(self.live_settings.read_bytes(), b'{"local": true}')
        self.assertEqual(self.package_settings.read_bytes(), SETTINGS)


# ---------------------------------------------------------------- adopted directories


class AdoptedDirectoryRecoveryTest(Sandbox):
    def unlinked_stage(self) -> str:
        stages = self.stages("install", "--harness", "claude")
        self.setUp()
        return next(s for s in stages if s.endswith(":unlinked"))

    def test_an_interruption_between_unlinking_and_creating_restores_the_legacy_link(self):
        stage = self.unlinked_stage()
        before = self.world()
        self.crash_at(stage, "install", "--harness", "claude")
        self.assertFalse(os.path.lexists(self.home / ".claude/agents"))
        self.assertExit(0, self.cli("recover"))
        self.assertEqual(self.world(), before)

    def test_a_failed_install_removes_adopted_directories_and_restores_their_links(self):
        before = self.world()
        self.crash_at("commit:before-manifest", "install")
        self.assertExit(0, self.cli("recover"))
        self.assertEqual(self.world(), before)

    def test_content_written_into_an_adopted_directory_is_kept_for_manual_recovery(self):
        def checkpoint(stage: str) -> None:
            if stage == "commit:before-manifest":
                write(self.home / ".claude/skills/new-by-claude/SKILL.md", "runtime\n")
                raise Crash(stage)
        with mock.patch.object(it, "_checkpoint", checkpoint), self.assertRaises(Crash):
            self.cli("install", "--harness", "claude")
        code, _, err = self.cli("recover")
        self.assertEqual(code, 4)
        self.assertIn(str(self.home / ".claude/skills"), err)
        self.assertEqual((self.home / ".claude/skills/new-by-claude/SKILL.md").read_text(), "runtime\n")


if __name__ == "__main__":
    unittest.main()
