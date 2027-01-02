#!/usr/bin/env python3
"""Tests for install_migration.py: recognizing legacy dotfiles links.

    python3 scripts/test_install_migration.py
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import install_migration as im  # noqa: E402
import install_plan as ip  # noqa: E402
import install_state  # noqa: E402
from install_state import Entry, HarnessRecord, Manifest, Source, VersionRecord  # noqa: E402
from test_install_harnesses import make_suite, write  # noqa: E402

DIGEST = "sha256:" + "0" * 64

SHA = "a" * 40
GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.com",
}

# The package links the dotfiles repository tracked, relative to the dotfiles root.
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
# What Stow left in the home directory for each package link.
HOME_LINKS = {
    ".claude/CLAUDE.md": "../dotfiles/claude/.claude/CLAUDE.md",
    ".claude/agents": "../dotfiles/claude/.claude/agents",
    ".claude/skills": "../dotfiles/claude/.claude/skills",
    ".codex/AGENTS.md": "../dotfiles/codex/.codex/AGENTS.md",
    ".codex/skills/alpha": "../../dotfiles/codex/.codex/skills/alpha",
    ".gemini/config/AGENTS.md": "../../dotfiles/antigravity/.gemini/config/AGENTS.md",
    ".gemini/config/hooks": "../../dotfiles/antigravity/.gemini/config/hooks",
    ".gemini/config/hooks.json": "../../dotfiles/antigravity/.gemini/config/hooks.json",
    ".gemini/config/skills": "../../dotfiles/antigravity/.gemini/config/skills",
}


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                   env={**os.environ, **GIT_ENV})


def link(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(text)


class Sandbox(unittest.TestCase):
    """A disposable home holding a complete legacy layout and a new suite revision."""

    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(os.path.realpath(scratch.name))
        self.home = self.root / "home"
        self.home.mkdir()
        self.dotfiles = self.home / "dotfiles"
        self.dotfiles.mkdir()
        self.checkout = self.dotfiles / "agent-suite"
        self.paths = install_state.resolve_paths({"HOME": str(self.home)})
        make_suite(self.paths.version(SHA))
        self.manifest = Manifest(versions={SHA: VersionRecord("upstream", DIGEST)})

    def legacy(self) -> None:
        make_suite(self.checkout)
        git(self.checkout, "init", "-q")
        git(self.checkout, "add", "-A")
        git(self.checkout, "commit", "-q", "-m", "suite")
        for rel, text in PACKAGE_LINKS.items():
            link(self.dotfiles / rel, text)
        for rel, text in HOME_LINKS.items():
            link(self.home / rel, text)

    def retire_packages(self) -> None:
        """A skipped transition: the dotfiles revision no longer holds the package links."""
        for package in ("claude", "codex", "antigravity"):
            shutil.rmtree(self.dotfiles / package)

    def recognize(self, *selected: str, membership=None) -> im.Recognition:
        return im.recognize(self.home, self.dotfiles, selected=selected or install_state.HARNESSES,
                            manifest=self.manifest, membership=membership)

    def plan(self, found: im.Recognition, *harnesses: str) -> ip.Plan:
        request = ip.Request(install=harnesses or install_state.HARNESSES, revision=SHA)
        return ip.plan(self.paths, self.manifest, request, recognizers=(found.recognizer,),
                       directory_recognizers=(found.directory_recognizer,), stale_links=found.stale_links)

    def link_of(self, found: im.Recognition, rel: str) -> im.LegacyLink:
        destination = self.home / rel
        for harness in found.harnesses.values():
            for legacy in harness.links:
                if legacy.destination == destination:
                    return legacy
        self.fail(f"no legacy link at {rel}")

    def kinds(self, result: ip.Plan) -> dict[str, str]:
        return {str(a.path.relative_to(self.home)): a.kind for a in result.actions
                if a.path.is_relative_to(self.home) and a.kind != ip.KEEP}

    def conflicts(self, result: ip.Plan) -> dict[str, str]:
        return {str(c.path.relative_to(self.home)): c.kind for c in result.conflicts}


class CompleteLegacyTest(Sandbox):
    def test_existing_intermediate_links_verify_every_legacy_entry(self):
        self.legacy()
        found = self.recognize()
        self.assertFalse(found.blocked, found.blockers)
        self.assertEqual({h: r.state for h, r in found.harnesses.items()},
                         {"claude": im.COMPLETE, "codex": im.COMPLETE, "antigravity": im.COMPLETE})
        self.assertEqual({str(l.destination.relative_to(self.home)): l.verdict
                          for h in found.harnesses.values() for l in h.links},
                         {rel: im.VERIFIED for rel in HOME_LINKS})

    def test_a_verified_layout_plans_adoption_with_no_conflicts(self):
        self.legacy()
        result = self.plan(self.recognize())
        self.assertFalse(result.blocked, result.conflicts)
        kinds = self.kinds(result)
        for rel in HOME_LINKS:
            if rel in (".claude/skills", ".claude/agents"):
                self.assertEqual(kinds[rel], ip.ADOPT_DIRECTORY)
            else:
                self.assertEqual(kinds[rel], ip.ADOPT, rel)
        self.assertEqual(kinds[".claude/skills/alpha"], ip.CREATE_LINK)
        adopt = next(a for a in result.actions if a.path == self.home / ".codex/AGENTS.md")
        self.assertIn(str(self.dotfiles / "codex/.codex/AGENTS.md"), adopt.reason)

    def test_recognition_changes_nothing(self):
        self.legacy()
        before = sorted((p, os.readlink(p) if p.is_symlink() else None) for p in self.root.rglob("*")
                        if ".git" not in p.parts)
        self.recognize()
        after = sorted((p, os.readlink(p) if p.is_symlink() else None) for p in self.root.rglob("*")
                       if ".git" not in p.parts)
        self.assertEqual(before, after)

    def test_the_recognizer_rechecks_the_link_text_it_saw(self):
        self.legacy()
        found = self.recognize()
        entry = next(e for e in _layout_entries(self, "codex") if e.destination.name == "AGENTS.md")
        self.assertIsNotNone(found.recognizer(entry, ip.Observed("link", HOME_LINKS[".codex/AGENTS.md"])))
        self.assertIsNone(found.recognizer(entry, ip.Observed("link", "../elsewhere/AGENTS.md")))
        self.assertIsNone(found.recognizer(entry, ip.Observed("file")))


class FoldedRootTest(Sandbox):
    def fold(self, rel: str, package: str) -> Path:
        """Replace a harness root with a link into its package, holding synthetic runtime files."""
        path, target = self.home / rel, self.dotfiles / package / rel
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        write(target / "auth.json", '{"token": "synthetic"}')
        link(path, os.path.relpath(target, path.parent))
        return path

    def assert_refused(self, rel: str, harness: str, package: str) -> None:
        self.legacy()
        folded = self.fold(rel, package)
        inspected = []
        real_lstat, real_scandir = os.lstat, os.scandir

        def lstat(path, *args, **kwargs):
            inspected.append(Path(path))
            return real_lstat(path, *args, **kwargs)

        def scandir(path="."):
            inspected.append(Path(path))
            return real_scandir(path)

        with mock.patch("os.lstat", lstat), mock.patch("os.scandir", scandir):
            found = self.recognize()
        self.assertTrue(found.blocked)
        self.assertEqual([(b.kind, b.harness, b.path) for b in found.blockers],
                         [(im.FOLDED_ROOT, harness, folded)])
        self.assertEqual(found.harnesses[harness].state, im.FOLDED)
        self.assertEqual(found.harnesses[harness].links, ())
        self.assertIn(str(folded), found.blockers[0].instructions)
        self.assertIn("folded Stow package", found.blockers[0].detail)
        below = [p for p in inspected if p != folded and p.is_relative_to(folded)]
        self.assertEqual(below, [], "inspected beneath a folded root")
        self.assertIsNone(found.recognizer(_layout_entries(self, "codex")[0],
                                           ip.Observed("link", HOME_LINKS[".codex/AGENTS.md"])))
        self.assertTrue(self.plan(found).blocked)

    def test_folded_claude_root_is_refused_before_traversal(self):
        self.assert_refused(".claude", "claude", "claude")

    def test_folded_codex_root_is_refused_before_traversal(self):
        self.assert_refused(".codex", "codex", "codex")

    def test_folded_gemini_root_is_refused_before_traversal(self):
        self.assert_refused(".gemini", "antigravity", "antigravity")

    def test_folded_gemini_config_is_refused_before_traversal(self):
        self.assert_refused(".gemini/config", "antigravity", "antigravity")

    def test_a_folded_root_of_an_unselected_harness_is_reported_without_blocking(self):
        self.legacy()
        folded = self.fold(".codex", "codex")
        found = self.recognize("antigravity")
        self.assertFalse(found.blocked)
        self.assertEqual(found.harnesses["codex"].folded.path, folded)


class SkippedTransitionTest(Sandbox):
    def test_dangling_intermediate_links_adopt_outside_claude_directories(self):
        self.legacy()
        self.retire_packages()
        found = self.recognize("codex", "antigravity")
        self.assertFalse(found.blocked)
        verdicts = {str(l.destination.relative_to(self.home)): (l.verdict, l.dangling)
                    for h in ("codex", "antigravity") for l in found.harnesses[h].links}
        self.assertEqual(verdicts, {rel: (im.SKIPPED_TRANSITION, True) for rel in HOME_LINKS
                                    if not rel.startswith(".claude")})
        result = self.plan(found, "codex", "antigravity")
        self.assertFalse(result.blocked, result.conflicts)
        self.assertEqual(self.kinds(result)[".codex/skills/alpha"], ip.ADOPT)

    def test_dangling_claude_directories_fail_closed_and_stop_the_whole_plan(self):
        self.legacy()
        self.retire_packages()
        found = self.recognize()
        self.assertEqual(sorted((b.kind, str(b.path.relative_to(self.home))) for b in found.blockers),
                         [(im.UNVERIFIED_CHILDREN, ".claude/agents"),
                          (im.UNVERIFIED_CHILDREN, ".claude/skills")])
        instructions = found.blockers[0].instructions
        self.assertIn(str(self.checkout / "skills"), instructions)
        self.assertIn(str(self.checkout / "platforms/claude/agents"), instructions)
        codex = next(e for e in _layout_entries(self, "codex") if e.destination.name == "AGENTS.md")
        self.assertIsNone(found.recognizer(codex, ip.Observed("link", HOME_LINKS[".codex/AGENTS.md"])))
        result = self.plan(found)
        self.assertTrue(result.blocked)
        self.assertNotIn(ip.ADOPT, self.kinds(result).values())

    def test_unselected_dangling_links_are_reported_and_never_adopted(self):
        self.legacy()
        self.retire_packages()
        found = self.recognize("codex")
        self.assertEqual({str(l.destination.relative_to(self.home)) for l in found.unselected_dangling},
                         {rel for rel in HOME_LINKS if not rel.startswith(".codex")})
        entry = _layout_entries(self, "antigravity")[0]
        rel = str(entry.destination.relative_to(self.home))
        self.assertIsNone(found.recognizer(entry, ip.Observed("link", HOME_LINKS[rel])))


class AmbiguousOwnershipTest(Sandbox):
    def assert_ambiguous(self, rel: str) -> None:
        found = self.recognize()
        self.assertEqual(self.link_of(found, rel).verdict, im.AMBIGUOUS)
        result = self.plan(found)
        self.assertNotIn(rel, {k for k, v in self.kinds(result).items() if v in (ip.ADOPT, ip.ADOPT_DIRECTORY)})
        self.assertIn(rel, self.conflicts(result))

    def test_a_home_link_outside_the_dotfiles_package_is_ambiguous(self):
        self.legacy()
        path = self.home / ".codex/AGENTS.md"
        path.unlink()
        path.symlink_to("../other/codex/.codex/AGENTS.md")
        self.assert_ambiguous(".codex/AGENTS.md")

    def test_an_absolute_home_link_is_not_the_relative_chain_stow_writes(self):
        self.legacy()
        path = self.home / ".codex/AGENTS.md"
        path.unlink()
        path.symlink_to(self.dotfiles / "codex/.codex/AGENTS.md")
        self.assert_ambiguous(".codex/AGENTS.md")

    def test_a_redirected_package_link_is_ambiguous(self):
        self.legacy()
        package = self.dotfiles / "codex/.codex/skills/alpha"
        package.unlink()
        package.symlink_to("../../../elsewhere/alpha")
        self.assert_ambiguous(".codex/skills/alpha")

    def test_a_real_file_at_the_package_path_is_ambiguous(self):
        self.legacy()
        package = self.dotfiles / "antigravity/.gemini/config/hooks.json"
        package.unlink()
        package.write_text("{}")
        self.assert_ambiguous(".gemini/config/hooks.json")

    def test_a_redirected_package_directory_is_ambiguous(self):
        self.legacy()
        moved = self.root / "moved-codex"
        os.rename(self.dotfiles / "codex", moved)
        (self.dotfiles / "codex").symlink_to(moved)
        self.assert_ambiguous(".codex/AGENTS.md")

    def test_a_redirected_legacy_checkout_is_ambiguous(self):
        self.legacy()
        moved = self.root / "moved-suite"
        os.rename(self.checkout, moved)
        self.checkout.symlink_to(moved)
        self.assert_ambiguous(".claude/skills")

    def test_a_matching_name_with_a_missing_target_proves_nothing(self):
        (self.home / ".codex").mkdir()
        (self.home / ".codex/AGENTS.md").symlink_to("../gone/AGENTS.md")
        self.assert_ambiguous(".codex/AGENTS.md")


class ClaudeChildrenTest(Sandbox):
    def assert_unmanaged(self, found: im.Recognition, rel: str, names: list[str]) -> None:
        self.assertEqual([(b.kind, b.path, ) for b in found.blockers],
                         [(im.UNMANAGED_CHILDREN, self.home / rel)])
        self.assertEqual(list(self.link_of(found, rel).unmanaged), names)
        self.assertIn(str(self.home / rel), found.blockers[0].instructions)
        result = self.plan(found)
        self.assertTrue(result.blocked)
        self.assertEqual(self.conflicts(result)[rel], ip.REDIRECTED_ANCESTOR)
        self.assertNotIn(ip.ADOPT, self.kinds(result).values())

    def test_committed_children_alone_adopt(self):
        self.legacy()
        link = self.link_of(self.recognize(), ".claude/skills")
        self.assertEqual((link.children_verified, link.unmanaged), (True, ()))

    def test_untracked_ignored_and_runtime_children_are_unmanaged(self):
        self.legacy()
        write(self.checkout / ".gitignore", "synced/\n.trash/\n")
        git(self.checkout, "add", ".gitignore")
        git(self.checkout, "commit", "-q", "-m", "ignore runtime")
        write(self.checkout / "skills/synced/SKILL.md")
        write(self.checkout / "skills/.trash/old/SKILL.md")
        write(self.checkout / "skills/personal/SKILL.md")
        self.assert_unmanaged(self.recognize(), ".claude/skills", [".trash", "personal", "synced"])

    def test_a_staged_but_uncommitted_skill_is_unmanaged(self):
        self.legacy()
        write(self.checkout / "skills/staged/SKILL.md")
        git(self.checkout, "add", "skills/staged")
        self.assert_unmanaged(self.recognize(), ".claude/skills", ["staged"])

    def test_a_staged_deletion_still_counts_the_committed_skill(self):
        self.legacy()
        git(self.checkout, "rm", "-q", "--cached", "skills/beta/SKILL.md")
        found = self.recognize()
        self.assertFalse(found.blocked, found.blockers)
        self.assertTrue(self.link_of(found, ".claude/skills").adoptable)

    def test_a_skill_directory_without_a_committed_skill_file_is_unmanaged(self):
        self.legacy()
        write(self.checkout / "skills/notes/README.md")
        git(self.checkout, "add", "skills/notes")
        git(self.checkout, "commit", "-q", "-m", "notes")
        self.assert_unmanaged(self.recognize(), ".claude/skills", ["notes"])

    def test_an_untracked_agent_is_unmanaged(self):
        self.legacy()
        write(self.checkout / "platforms/claude/agents/mine.md")
        self.assert_unmanaged(self.recognize(), ".claude/agents", ["mine.md"])

    def test_a_staged_agent_deletion_still_counts_the_committed_agent(self):
        self.legacy()
        git(self.checkout, "rm", "-q", "--cached", "platforms/claude/agents/code-reviewer.md")
        self.assertFalse(self.recognize().blocked)

    def test_an_unavailable_commit_is_unverified_without_falling_back_to_dotfiles(self):
        self.legacy()
        git(self.dotfiles, "init", "-q")
        git(self.dotfiles, "add", "-A")
        git(self.dotfiles, "commit", "-q", "-m", "dotfiles")
        shutil.rmtree(self.checkout / ".git")
        found = self.recognize()
        self.assertEqual(sorted(b.kind for b in found.blockers), [im.UNVERIFIED_CHILDREN] * 2)
        self.assertIs(self.link_of(found, ".claude/skills").children_verified, False)
        self.assertTrue(self.plan(found).blocked)

    def test_a_hostile_partial_clone_runs_nothing_and_is_unverified(self):
        self.legacy()
        marker = self.root / "ssh-ran"
        git(self.checkout, "config", "core.repositoryformatversion", "1")
        git(self.checkout, "config", "extensions.partialclone", "origin")
        git(self.checkout, "config", "remote.origin.url", "ssh://example.invalid/suite.git")
        git(self.checkout, "config", "remote.origin.promisor", "true")
        git(self.checkout, "config", "core.sshCommand", f"touch '{marker}'; false")
        tree = subprocess.run(["git", "-C", str(self.checkout), "rev-parse", "HEAD:skills"], check=True,
                              capture_output=True, text=True).stdout.strip()
        (self.checkout / ".git/objects" / tree[:2] / tree[2:]).unlink()  # ls-tree would fetch it lazily
        for selected in (("claude",), install_state.HARNESSES):
            found = self.recognize(*selected)
            self.assertIn(im.UNVERIFIED_CHILDREN, [b.kind for b in found.blockers])
        self.assertFalse(marker.exists())

    def test_a_checkout_whose_configuration_runs_programs_is_unverified(self):
        self.legacy()
        include = self.root / "included.gitconfig"
        include.write_text("[core]\n\tpager = cat\n")
        git(self.checkout, "config", "include.path", str(include))
        found = self.recognize("claude")
        self.assertEqual(sorted(b.kind for b in found.blockers), [im.UNVERIFIED_CHILDREN] * 2)

    def test_a_checkout_with_no_commit_is_unverified(self):
        self.legacy()
        shutil.rmtree(self.checkout / ".git")
        git(self.checkout, "init", "-q")
        self.assertEqual(sorted(b.kind for b in self.recognize().blockers), [im.UNVERIFIED_CHILDREN] * 2)

    def test_claude_children_are_left_unchecked_when_claude_is_unselected(self):
        self.legacy()
        write(self.checkout / "skills/personal/SKILL.md")
        found = self.recognize("codex")
        self.assertFalse(found.blocked)
        self.assertIsNone(self.link_of(found, ".claude/skills").children_verified)


class StateTest(Sandbox):
    def test_a_fresh_home_has_nothing_to_adopt(self):
        found = self.recognize()
        self.assertEqual({r.state for r in found.harnesses.values()}, {im.FRESH})
        self.assertFalse(found.blocked)

    def test_recorded_entries_with_no_legacy_links_are_migrated(self):
        self.manifest = Manifest(harnesses={"codex": HarnessRecord("stable")}, current=SHA,
                                 versions={SHA: VersionRecord("upstream", DIGEST)})
        self.assertEqual(self.recognize().harnesses["codex"].state, im.MIGRATED)

    def test_a_missing_legacy_link_is_partial(self):
        self.legacy()
        (self.home / ".gemini/config/hooks").unlink()
        self.assertEqual(self.recognize().harnesses["antigravity"].state, im.PARTIAL)

    def test_a_missing_member_skill_link_is_partial(self):
        self.legacy()
        members = {e.destination for e in _layout_entries(self, "codex")}
        members.add(self.home / ".codex/skills/beta")
        self.assertEqual(self.recognize(membership={"codex": members}).harnesses["codex"].state, im.PARTIAL)

    def test_legacy_links_beside_recorded_entries_are_partial(self):
        self.legacy()
        entry = Entry(str(self.home / ".codex/skills/beta"), "codex", install_state.DIRECTORY_LINK,
                      "x", "y", Source("revision", SHA), "created")
        self.manifest = Manifest(entries=(entry,), versions={SHA: VersionRecord("upstream", DIGEST)})
        self.assertEqual(self.recognize().harnesses["codex"].state, im.PARTIAL)


class StaleCodexLinkTest(Sandbox):
    def test_only_proven_stale_links_are_removable(self):
        self.legacy()
        link(self.dotfiles / "codex/.codex/skills/retired", "../../../agent-suite/platforms/codex/skills/retired")
        link(self.home / ".codex/skills/retired", "../../dotfiles/codex/.codex/skills/retired")
        link(self.home / ".codex/skills/mystery", "../../somewhere/mystery")
        (self.home / ".codex/skills/.system").mkdir()
        members = {e.destination for e in _layout_entries(self, "codex")}
        found = self.recognize(membership={"codex": members})
        self.assertEqual([l.destination.name for l in found.removable], ["retired"])
        self.assertEqual([l.destination.name for l in found.unproven_stale], ["mystery"])
        self.assertEqual(found.harnesses["codex"].state, im.COMPLETE)

    def test_without_membership_nothing_is_stale(self):
        self.legacy()
        self.assertEqual(self.recognize().removable, ())

    def test_the_plan_removes_proven_stale_links_and_reports_unproven_ones_into_the_dotfiles(self):
        self.legacy()
        link(self.dotfiles / "codex/.codex/skills/retired", "../../../agent-suite/platforms/codex/skills/retired")
        link(self.home / ".codex/skills/retired", "../../dotfiles/codex/.codex/skills/retired")
        link(self.dotfiles / "codex/.codex/skills/odd", "../../../elsewhere/odd")
        link(self.home / ".codex/skills/odd", "../../dotfiles/codex/.codex/skills/odd")
        link(self.home / ".codex/skills/mine", "../../my-skills/mine")
        members = {e.destination for e in _layout_entries(self, "codex")}
        found = self.recognize("codex", membership={"codex": members})
        self.assertEqual([(l.path.name, l.proven) for l in found.stale_links], [("retired", True), ("odd", False)])
        result = self.plan(found, "codex")
        self.assertEqual(self.kinds(result)[".codex/skills/retired"], ip.REMOVE_LINK)
        self.assertEqual(self.conflicts(result), {".codex/skills/odd": ip.LEGACY_LINK})
        self.assertNotIn(".codex/skills/mine", self.kinds(result))

    def test_a_stale_link_changed_since_recognition_is_left_in_place(self):
        self.legacy()
        link(self.dotfiles / "codex/.codex/skills/retired", "../../../agent-suite/platforms/codex/skills/retired")
        link(self.home / ".codex/skills/retired", "../../dotfiles/codex/.codex/skills/retired")
        members = {e.destination for e in _layout_entries(self, "codex")}
        found = self.recognize("codex", membership={"codex": members})
        os.unlink(self.home / ".codex/skills/retired")
        link(self.home / ".codex/skills/retired", "../../personal/retired")
        self.assertEqual(self.conflicts(self.plan(found, "codex")), {".codex/skills/retired": ip.LEGACY_LINK})


class LegacySettingsTest(Sandbox):
    def setUp(self) -> None:
        super().setUp()
        self.legacy()
        self.package = self.dotfiles / "claude/.claude/settings.json"
        self.destination = self.home / ".claude/settings.json"
        self.package.write_text("{}")

    def test_a_verified_link_to_the_package_file_is_migrated_from_a_link(self):
        link(self.destination, "../dotfiles/claude/.claude/settings.json")
        found = self.recognize("claude")
        self.assertEqual(found.settings, im.LegacySettings(self.destination, self.package, "link",
                                                           "../dotfiles/claude/.claude/settings.json"))

    def test_an_absent_destination_beside_a_package_file_is_migrated_from_absence(self):
        self.assertEqual(self.recognize("claude").settings,
                         im.LegacySettings(self.destination, self.package, "missing", None))

    def test_nothing_is_migrated_without_a_package_file_or_through_an_unproven_link(self):
        link(self.destination, str(self.package))  # absolute: not what Stow writes
        self.assertIsNone(self.recognize("claude").settings)
        os.unlink(self.destination)
        self.destination.write_text("{}")
        self.assertIsNone(self.recognize("claude").settings)
        os.unlink(self.destination)
        os.unlink(self.package)
        self.assertIsNone(self.recognize("claude").settings)

    def test_a_redirected_package_directory_proves_nothing(self):
        moved = self.root / "moved"
        os.rename(self.dotfiles / "claude/.claude", moved)
        (self.dotfiles / "claude/.claude").symlink_to(moved)
        self.assertIsNone(self.recognize("claude").settings)

    def test_settings_are_left_alone_when_claude_is_unselected_or_folded(self):
        self.assertIsNone(self.recognize("codex").settings)
        shutil.rmtree(self.home / ".claude")
        link(self.home / ".claude", "dotfiles/claude/.claude")
        self.assertIsNone(self.recognize("claude").settings)


class DotfilesRootTest(Sandbox):
    def test_the_root_must_be_an_absolute_real_directory(self):
        (self.root / "alias").symlink_to(self.dotfiles)
        for bad in (Path("dotfiles"), self.root / "alias", self.root / "missing", self.root / "home/../dotfiles"):
            with self.subTest(bad=bad), self.assertRaises(im.MigrationError):
                im.recognize(self.home, bad, selected=("codex",))

    def test_an_unknown_harness_is_rejected(self):
        with self.assertRaises(ValueError):
            im.recognize(self.home, self.dotfiles, selected=("vim",))


def _layout_entries(case: Sandbox, harness: str):
    from install_harnesses import describe
    return describe(harness, suite_root=case.paths.version(SHA),
                    active_root=case.paths.active_link(harness), home=case.home).entries


if __name__ == "__main__":
    unittest.main()
