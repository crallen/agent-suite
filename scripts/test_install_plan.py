#!/usr/bin/env python3
"""Tests for install_plan.py: reconciling desired, owned and actual entries.

    python3 scripts/test_install_plan.py
"""

from __future__ import annotations

import dataclasses
import os
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import install_plan as ip  # noqa: E402
import install_state  # noqa: E402
from install_state import Entry, HarnessRecord, Manifest, Source, VersionRecord  # noqa: E402
from test_install_harnesses import make_suite  # noqa: E402

DIGEST = "sha256:" + "0" * 64

SHA_A = "a" * 40
SHA_B = "b" * 40


def snapshot(root: Path) -> dict[str, tuple]:
    """Every path under `root` with its type, link text or bytes, never following links."""
    found = {}
    for directory, names, files in os.walk(root):
        for name in names + files:
            path = Path(directory) / name
            info = os.lstat(path)
            if stat.S_ISLNK(info.st_mode):
                found[str(path)] = ("link", os.readlink(path))
            elif stat.S_ISDIR(info.st_mode):
                found[str(path)] = ("dir", info.st_mtime_ns)
            else:
                found[str(path)] = ("file", path.read_bytes(), info.st_mtime_ns)
    return found


class Sandbox(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(os.path.realpath(scratch.name))
        self.home = self.root / "home"
        self.home.mkdir()
        self.paths = install_state.resolve_paths({"HOME": str(self.home)})
        self.version(SHA_A)
        self.manifest = Manifest(versions={SHA_A: VersionRecord("upstream", DIGEST)})

    def version(self, sha: str, **members) -> Path:
        return make_suite(self.paths.version(sha), **members)

    def plan(self, *install: str, uninstall=(), revision=None, recognizers=()) -> ip.Plan:
        request = ip.Request(install=install, uninstall=tuple(uninstall), revision=revision)
        return ip.plan(self.paths, self.manifest, request, recognizers)

    def installed(self, *harnesses: str, revision: str = SHA_A) -> ip.Plan:
        """Plan and apply an install, standing in for the transaction."""
        result = self.plan(*harnesses, revision=revision)
        self.assertFalse(result.blocked, result.conflicts)
        self.apply(result)
        return result

    def apply(self, result: ip.Plan) -> None:
        for action in result.changes:
            path = action.path
            if action.kind == ip.CREATE_DIRECTORY:
                path.mkdir()
            elif action.kind in (ip.SET_ACTIVATION, ip.CREATE_LINK, ip.REPLACE_LINK, ip.REPAIR_LINK, ip.ADOPT):
                path.parent.mkdir(parents=True, exist_ok=True)
                if os.path.lexists(path):
                    shutil.rmtree(path) if path.is_dir() and not path.is_symlink() else path.unlink()
                path.symlink_to(action.link_target)
            elif action.kind in (ip.REMOVE_LINK, ip.REMOVE_ACTIVATION):
                path.unlink()
            elif action.kind == ip.REMOVE_DIRECTORY and not any(path.iterdir()):
                path.rmdir()
        if result.current_after:
            current = self.paths.current
            if current.is_symlink():
                current.unlink()
            current.symlink_to(self.paths.version(result.current_after))
        planned = set(result.harnesses)
        entries = [e for e in self.manifest.entries if e.harness not in planned]
        entries += [a.record for a in result.actions if a.record is not None]
        harnesses = {h: r for h, r in self.manifest.harnesses.items() if h not in planned}
        harnesses.update({h: r for h, r in result.harness_records.items() if r is not None})
        versions = dict(self.manifest.versions)
        if result.current_after:
            versions.setdefault(result.current_after, VersionRecord("upstream", DIGEST))
        self.manifest = Manifest(tuple(entries), versions, harnesses, result.current_after)
        install_state.manifest_from_json(install_state.manifest_to_json(self.manifest), Path("test"))

    def kinds(self, result: ip.Plan) -> dict[Path, str]:
        return {a.path: a.kind for a in result.actions}

    def conflicts(self, result: ip.Plan) -> dict[Path | None, str]:
        return {c.path: c.kind for c in result.conflicts}

    def active(self, harness: str) -> Path:
        return self.paths.active_link(harness)


class FreshInstallTest(Sandbox):
    def test_fresh_codex_install_plans_directories_links_and_activation(self):
        result = self.plan("codex", revision=SHA_A)
        codex = self.home / ".codex"
        self.assertFalse(result.blocked)
        self.assertEqual(result.harnesses, ("codex",))
        self.assertEqual([(a.kind, a.path) for a in result.actions], [
            (ip.SET_ACTIVATION, self.active("codex")),
            (ip.CREATE_DIRECTORY, codex),
            (ip.CREATE_DIRECTORY, codex / "skills"),
            (ip.CREATE_LINK, codex / "AGENTS.md"),
            (ip.CREATE_LINK, codex / "skills/alpha"),
        ])
        self.assertEqual(result.actions[0].link_target, str(self.paths.current))

    def test_link_records_carry_what_verification_needs(self):
        result = self.plan("codex", revision=SHA_A)
        skill = next(a for a in result.actions if a.path == self.home / ".codex/skills/alpha")
        self.assertEqual(skill.link_target, str(self.active("codex") / "platforms/codex/skills/alpha"))
        self.assertEqual(skill.record, Entry(
            destination=str(self.home / ".codex/skills/alpha"),
            harness="codex",
            entry_type=install_state.DIRECTORY_LINK,
            link_target=skill.link_target,
            resolved_target=str(self.paths.version(SHA_A) / "platforms/codex/skills/alpha"),
            source=Source("revision", SHA_A),
            origin="created",
        ))
        agents = next(a for a in result.actions if a.path == self.home / ".codex/AGENTS.md")
        self.assertEqual(agents.record.entry_type, install_state.FILE_LINK)

    def test_dry_run_mutates_nothing_and_takes_no_lock(self):
        (self.home / ".codex/skills").mkdir(parents=True)
        (self.home / ".codex/skills/alpha").write_text("personal\n")  # a conflict, too
        before = snapshot(self.root)
        result = self.plan("claude", "codex", "antigravity", revision=SHA_A)
        self.assertTrue(result.blocked)
        self.assertEqual(snapshot(self.root), before)
        self.assertFalse(self.paths.state.exists())

    def test_plans_are_deterministic(self):
        self.installed("claude", "codex", revision=SHA_A)
        self.version(SHA_B, codex=("beta",))
        first = self.plan("codex", revision=SHA_B).to_json()
        shuffled = dataclasses.replace(self.manifest, entries=tuple(reversed(self.manifest.entries)))
        self.manifest = shuffled
        self.assertEqual(self.plan("codex", revision=SHA_B).to_json(), first)
        self.assertEqual(self.plan("codex", revision=SHA_B).to_json(), first)

    def test_a_reinstall_of_a_healthy_installation_changes_nothing(self):
        self.installed("claude", "codex", "antigravity", revision=SHA_A)
        result = self.plan("claude", "codex", "antigravity")
        self.assertFalse(result.blocked)
        self.assertEqual(result.changes, ())
        self.assertTrue(all(a.record is not None for a in result.actions
                            if a.entry_type in install_state.LINK_TYPES))

    def test_existing_real_directories_are_kept_but_not_claimed(self):
        (self.home / ".codex/skills").mkdir(parents=True)
        result = self.plan("codex", revision=SHA_A)
        kept = [a for a in result.actions if a.entry_type == install_state.DIRECTORY]
        self.assertEqual([(a.kind, a.record) for a in kept], [(ip.KEEP, None), (ip.KEEP, None)])

    def test_personal_and_bundled_children_are_left_alone(self):
        skills = self.home / ".codex/skills"
        (skills / ".system").mkdir(parents=True)
        (skills / "mine").mkdir()
        (skills / "linked").symlink_to(self.root)
        result = self.plan("codex", revision=SHA_A)
        self.assertFalse(result.blocked)
        touched = {a.path for a in result.actions}
        self.assertFalse(touched & {skills / ".system", skills / "mine", skills / "linked"})

    def test_claude_settings_requirements_pass_through(self):
        result = self.plan("claude", "codex", revision=SHA_A)
        self.assertEqual(set(result.settings), {"claude"})
        self.assertEqual(result.settings["claude"].destination, self.home / ".claude/settings.json")

    def test_a_stable_install_without_any_revision_is_a_conflict(self):
        result = self.plan("codex")
        self.assertEqual(self.conflicts(result), {None: ip.NO_REVISION})
        self.assertEqual(result.actions, ())

    def test_invalid_requests_are_refused(self):
        for request in (ip.Request(install=("vim",)),
                        ip.Request(install=("codex",), uninstall=("codex",)),
                        ip.Request(install=("codex",), revision="main")):
            with self.subTest(request=request), self.assertRaises(ValueError):
                ip.plan(self.paths, self.manifest, request)


class ConflictTest(Sandbox):
    def test_real_file_and_unknown_link_at_required_paths_are_all_reported(self):
        codex = self.home / ".codex"
        (codex / "skills").mkdir(parents=True)
        (codex / "AGENTS.md").write_text("personal\n")
        (codex / "skills/alpha").symlink_to(self.root / "elsewhere")
        result = self.plan("codex", revision=SHA_A)
        self.assertTrue(result.blocked)
        self.assertEqual(self.conflicts(result), {
            codex / "AGENTS.md": ip.REAL_ENTRY,
            codex / "skills/alpha": ip.UNKNOWN_LINK,
        })

    def test_an_unrecorded_link_is_a_conflict_even_when_its_text_matches(self):
        self.installed("codex", revision=SHA_A)
        self.manifest = dataclasses.replace(self.manifest, entries=())
        result = self.plan("codex")
        self.assertEqual(set(self.conflicts(result).values()), {ip.UNKNOWN_LINK})

    def test_a_manually_redirected_managed_link_is_a_conflict(self):
        self.installed("codex", revision=SHA_A)
        skill = self.home / ".codex/skills/alpha"
        skill.unlink()
        skill.symlink_to(self.root / "my-fork")
        result = self.plan("codex")
        self.assertEqual(self.conflicts(result), {skill: ip.REDIRECTED_LINK})

    def test_a_managed_link_replaced_by_a_real_directory_is_a_conflict(self):
        self.installed("codex", revision=SHA_A)
        skill = self.home / ".codex/skills/alpha"
        skill.unlink()
        skill.mkdir()
        self.assertEqual(self.conflicts(self.plan("codex")), {skill: ip.REAL_ENTRY})

    def test_a_conflict_in_one_harness_blocks_the_whole_plan(self):
        (self.home / ".gemini/config").mkdir(parents=True)
        (self.home / ".gemini/config/AGENTS.md").write_text("personal\n")
        result = self.plan("codex", "antigravity", revision=SHA_A)
        self.assertTrue(result.blocked)
        self.assertIn(ip.CREATE_LINK, {a.kind for a in result.actions if a.harness == "codex"})

    def test_an_activation_path_that_is_not_a_link_is_a_conflict(self):
        self.active("codex").mkdir(parents=True)
        result = self.plan("codex", revision=SHA_A)
        self.assertEqual(self.conflicts(result), {self.active("codex"): ip.UNSAFE_PATH})

    def test_a_recorded_destination_outside_home_is_refused(self):
        stray = Entry(str(self.root / "outside"), "codex", install_state.FILE_LINK, "/x", "/x",
                      Source("revision", SHA_A), "created")
        self.manifest = dataclasses.replace(self.manifest, entries=(stray,))
        result = self.plan("codex", revision=SHA_A)
        self.assertEqual(self.conflicts(result)[self.root / "outside"], ip.UNSAFE_PATH)
        self.assertNotIn(self.root / "outside", self.kinds(result))


class RedirectedAncestorTest(Sandbox):
    def fold(self, link: Path) -> Path:
        """Replace `link` with a link into a package tree holding suite-looking content."""
        package = self.root / "dotfiles" / link.name
        (package / "skills").mkdir(parents=True)
        (package / "CLAUDE.md").write_text("package\n")
        (package / "skills/alpha").symlink_to(self.active("claude") / "skills/alpha")
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(package)
        return package

    def test_a_folded_claude_root_is_refused_without_looking_inside(self):
        claude = self.home / ".claude"
        self.fold(claude)
        before = snapshot(self.root)
        result = self.plan("claude", revision=SHA_A)
        self.assertEqual(self.conflicts(result), {claude: ip.REDIRECTED_ANCESTOR})
        self.assertFalse([a for a in result.actions if a.path.is_relative_to(claude)])
        self.assertEqual(snapshot(self.root), before)

    def test_a_redirected_skills_directory_blocks_only_entries_beneath_it(self):
        skills = self.home / ".codex/skills"
        skills.parent.mkdir()
        skills.symlink_to(self.root)
        result = self.plan("codex", revision=SHA_A)
        self.assertEqual(self.conflicts(result), {skills: ip.REDIRECTED_ANCESTOR})
        self.assertEqual(self.kinds(result)[self.home / ".codex/AGENTS.md"], ip.CREATE_LINK)
        self.assertFalse([a for a in result.actions if a.path.is_relative_to(skills)])

    def test_owned_entries_below_a_redirect_are_never_removed(self):
        self.installed("codex", revision=SHA_A)
        skills = self.home / ".codex/skills"
        os.rename(skills, self.root / "moved")
        skills.symlink_to(self.root / "moved")
        self.version(SHA_B, codex=("beta",))
        result = self.plan("codex", revision=SHA_B)
        self.assertEqual(self.conflicts(result), {skills: ip.REDIRECTED_ANCESTOR})
        self.assertFalse([a for a in result.actions if a.path.is_relative_to(skills)])

    def test_a_file_where_a_directory_belongs_is_a_conflict(self):
        (self.home / ".gemini").write_text("not a directory\n")
        result = self.plan("antigravity", revision=SHA_A)
        self.assertEqual(self.conflicts(result), {self.home / ".gemini": ip.NOT_A_DIRECTORY})


class MissingSourceTest(Sandbox):
    def test_a_missing_revision_is_an_inventory_conflict_and_plans_no_removals(self):
        self.installed("codex", revision=SHA_A)
        result = self.plan("codex", revision=SHA_B)
        self.assertEqual(self.conflicts(result), {self.paths.version(SHA_B): ip.INVENTORY})
        self.assertEqual(result.actions, ())

    def test_an_incomplete_inventory_never_implies_zero_members(self):
        self.installed("codex", revision=SHA_A)
        shutil.rmtree(self.paths.version(SHA_A) / "platforms/codex/skills")
        result = self.plan("codex")
        self.assertEqual({c.kind for c in result.conflicts}, {ip.INVENTORY})
        self.assertFalse([a for a in result.actions if a.kind in (ip.REMOVE_LINK, ip.RELEASE)])

    def test_a_missing_development_checkout_is_an_inventory_conflict(self):
        checkout = self.root / "checkout"
        self.manifest = dataclasses.replace(
            self.manifest, harnesses={"codex": HarnessRecord("development", str(checkout))})
        result = self.plan("codex")
        self.assertEqual(self.conflicts(result), {checkout: ip.INVENTORY})

    def test_a_development_harness_links_through_its_checkout(self):
        checkout = make_suite(self.root / "checkout")
        self.manifest = dataclasses.replace(
            self.manifest, harnesses={"codex": HarnessRecord("development", str(checkout))})
        result = self.plan("codex")
        self.assertFalse(result.blocked)
        self.assertEqual(result.actions[0].link_target, str(checkout))
        skill = next(a for a in result.actions if a.path == self.home / ".codex/skills/alpha")
        self.assertEqual(skill.record.source, Source("development", str(checkout)))


class RemovalTest(Sandbox):
    def setUp(self) -> None:
        super().setUp()
        self.installed("codex", revision=SHA_A)
        self.version(SHA_B, codex=("beta",))
        self.alpha = self.home / ".codex/skills/alpha"

    def test_a_removed_upstream_entry_removes_only_its_verified_link(self):
        result = self.plan("codex", revision=SHA_B)
        kinds = self.kinds(result)
        self.assertEqual(kinds[self.alpha], ip.REMOVE_LINK)
        self.assertEqual(kinds[self.home / ".codex/skills/beta"], ip.CREATE_LINK)
        self.assertIsNone(next(a for a in result.actions if a.path == self.alpha).record)
        self.apply(result)
        self.assertFalse(os.path.lexists(self.alpha))
        self.assertEqual(self.plan("codex").changes, ())

    def test_a_stale_link_the_user_redirected_is_released_not_removed(self):
        self.alpha.unlink()
        self.alpha.symlink_to(self.root / "mine")
        action = next(a for a in self.plan("codex", revision=SHA_B).actions if a.path == self.alpha)
        self.assertEqual((action.kind, action.record), (ip.RELEASE, None))

    def test_a_stale_entry_already_gone_is_released(self):
        self.alpha.unlink()
        self.assertEqual(self.kinds(self.plan("codex", revision=SHA_B))[self.alpha], ip.RELEASE)

    def test_a_dangling_managed_link_is_repaired_from_a_valid_source(self):
        self.active("codex").unlink()
        result = self.plan("codex")
        self.assertFalse(result.blocked)
        self.assertEqual(self.kinds(result)[self.alpha], ip.REPAIR_LINK)
        self.assertEqual(self.kinds(result)[self.active("codex")], ip.SET_ACTIVATION)

    def test_a_managed_link_at_its_recorded_but_outdated_target_is_replaced(self):
        old = self.root / "old-data/active/codex/platforms/codex/skills/alpha"
        self.alpha.unlink()
        self.alpha.symlink_to(old)
        self.manifest = dataclasses.replace(self.manifest, entries=tuple(
            dataclasses.replace(e, link_target=str(old)) if e.destination == str(self.alpha) else e
            for e in self.manifest.entries))
        self.assertEqual(self.kinds(self.plan("codex"))[self.alpha], ip.REPLACE_LINK)

    def test_uninstall_removes_verified_entries_and_keeps_personal_content(self):
        personal = self.home / ".codex/skills/mine"
        personal.mkdir()
        result = self.plan(uninstall=("codex",))
        self.assertFalse(result.blocked)
        self.assertEqual(result.harness_records, {"codex": None})
        self.assertEqual(self.kinds(result), {
            self.active("codex"): ip.REMOVE_ACTIVATION,
            self.home / ".codex/AGENTS.md": ip.REMOVE_LINK,
            self.alpha: ip.REMOVE_LINK,
            self.home / ".codex/skills": ip.REMOVE_DIRECTORY,
            self.home / ".codex": ip.REMOVE_DIRECTORY,
        })
        self.assertEqual([a.path for a in result.actions][-2:],
                         [self.home / ".codex/skills", self.home / ".codex"])
        self.apply(result)
        self.assertTrue(personal.is_dir())
        self.assertEqual(self.manifest.entries, ())


class CurrentSwitchTest(Sandbox):
    def setUp(self) -> None:
        super().setUp()
        self.checkout = make_suite(self.root / "checkout")
        self.installed("claude", "codex", revision=SHA_A)
        self.manifest = dataclasses.replace(self.manifest, harnesses={
            **self.manifest.harnesses, "antigravity": HarnessRecord("development", str(self.checkout))})
        self.version(SHA_B)

    def test_changing_current_plans_every_installed_stable_harness(self):
        result = self.plan("codex", revision=SHA_B)
        self.assertEqual(result.harnesses, ("claude", "codex"))
        self.assertTrue(result.changes_current)
        claude = next(a for a in result.actions if a.path == self.home / ".claude/CLAUDE.md")
        self.assertEqual(claude.record.source, Source("revision", SHA_B))

    def test_without_a_current_change_only_selected_harnesses_are_planned(self):
        self.assertEqual(self.plan("codex").harnesses, ("codex",))
        self.assertEqual(self.plan("codex", revision=SHA_A).harnesses, ("codex",))

    def test_a_conflict_in_an_unselected_stable_harness_blocks_the_switch(self):
        (self.home / ".claude/CLAUDE.md").unlink()
        (self.home / ".claude/CLAUDE.md").write_text("personal\n")
        result = self.plan("codex", revision=SHA_B)
        self.assertEqual(self.conflicts(result), {self.home / ".claude/CLAUDE.md": ip.REAL_ENTRY})

    def test_a_harness_being_uninstalled_is_not_replanned(self):
        result = self.plan(uninstall=("claude",), revision=SHA_B)
        self.assertEqual(result.harnesses, ("claude", "codex"))
        self.assertEqual(result.harness_records["claude"], None)


class RecognizerTest(Sandbox):
    def test_an_adoptable_verdict_plans_adoption(self):
        skill = self.home / ".codex/skills/alpha"
        skill.parent.mkdir(parents=True)
        skill.symlink_to(self.root / "dotfiles/agent-suite/skills/alpha")
        seen = []

        def legacy(desired, observed):
            seen.append((desired.destination, observed))
            return ip.Adoptable("legacy package link") if observed.kind == "link" else None

        result = self.plan("codex", revision=SHA_A, recognizers=(legacy,))
        self.assertFalse(result.blocked)
        action = next(a for a in result.actions if a.path == skill)
        self.assertEqual((action.kind, action.record.origin, action.reason),
                         (ip.ADOPT, "adopted", "legacy package link"))
        self.assertEqual(seen, [(skill, ip.Observed("link", str(self.root / "dotfiles/agent-suite/skills/alpha")))])

    def test_without_a_verdict_the_entry_stays_a_conflict(self):
        skill = self.home / ".codex/skills/alpha"
        skill.parent.mkdir(parents=True)
        skill.symlink_to(self.root / "dotfiles")
        result = self.plan("codex", revision=SHA_A, recognizers=(lambda d, o: None,))
        self.assertEqual(self.conflicts(result), {skill: ip.UNKNOWN_LINK})

    def plan_directories(self, *recognizers) -> ip.Plan:
        request = ip.Request(install=("claude",), revision=SHA_A)
        return ip.plan(self.paths, self.manifest, request, directory_recognizers=recognizers)

    def legacy_skills_link(self) -> Path:
        skills = self.home / ".claude/skills"
        skills.parent.mkdir()
        (self.root / "dotfiles").mkdir()
        skills.symlink_to(self.root / "dotfiles")
        return skills

    def test_a_vouched_directory_link_becomes_a_real_directory_with_fresh_children(self):
        skills = self.legacy_skills_link()
        seen = []

        def legacy(harness, directory, observed):
            seen.append((harness, directory, observed))
            return ip.Adoptable("legacy skills link")

        result = self.plan_directories(legacy)
        self.assertFalse(result.blocked, result.conflicts)
        kinds = self.kinds(result)
        self.assertEqual(kinds[skills], ip.ADOPT_DIRECTORY)
        self.assertEqual(kinds[skills / "alpha"], ip.CREATE_LINK)
        adopt = next(a for a in result.actions if a.path == skills)
        self.assertEqual((adopt.observed, adopt.record.origin, adopt.reason),
                         (ip.Observed("link", str(self.root / "dotfiles")), "adopted", "legacy skills link"))
        self.assertEqual(seen, [("claude", skills, ip.Observed("link", str(self.root / "dotfiles")))])
        order = [a.path for a in result.changes]
        self.assertLess(order.index(skills), order.index(skills / "alpha"))

    def test_an_unvouched_directory_link_stays_a_redirected_ancestor(self):
        skills = self.legacy_skills_link()
        result = self.plan_directories(lambda h, d, o: None)
        self.assertEqual(self.conflicts(result), {skills: ip.REDIRECTED_ANCESTOR})
        self.assertFalse([a for a in result.actions if a.path.is_relative_to(skills)])

    def test_a_directory_recognizer_is_never_asked_about_real_entries(self):
        claude = self.home / ".claude"
        claude.mkdir()
        (claude / "skills").write_text("not a directory\n")
        result = self.plan_directories(lambda h, d, o: ip.Adoptable("anything"))
        self.assertEqual(self.conflicts(result), {claude / "skills": ip.NOT_A_DIRECTORY})


class JsonTest(Sandbox):
    def test_json_plan_names_paths_actions_and_conflicts(self):
        (self.home / ".codex").mkdir()
        (self.home / ".codex/AGENTS.md").write_text("private contents\n")
        document = self.plan("codex", revision=SHA_A).to_json()
        self.assertEqual(document["current"], {"before": None, "after": SHA_A})
        self.assertTrue(document["blocked"])
        self.assertEqual(document["conflicts"][0]["kind"], ip.REAL_ENTRY)
        self.assertNotIn("private contents", repr(document))


class HarnessVocabularyTest(unittest.TestCase):
    def test_one_definition_of_harnesses_and_entry_types(self):
        import install_harnesses
        self.assertIs(install_harnesses.HARNESSES, install_state.HARNESSES)
        self.assertEqual(set(install_state.LINK_TYPES),
                         {install_harnesses.FILE_LINK, install_harnesses.DIRECTORY_LINK})


if __name__ == "__main__":
    unittest.main()
