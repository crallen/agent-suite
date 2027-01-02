#!/usr/bin/env python3
"""Tests for install_harnesses.py: adapters describe desired harness entries.

    python3 scripts/test_install_harnesses.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import install_harnesses as ih  # noqa: E402

REPO = Path(__file__).resolve().parent.parent

SETTINGS_EXAMPLE = {
    "permissions": {"deny": ["Read(./.env)", "Read(**/*.pem)"], "defaultMode": "auto"},
    "hooks": {
        "PostToolUse": [
            {"matcher": "Write|Edit", "hooks": [{"type": "command", "command": "exit 0"}]},
        ],
    },
    "effortLevel": "high",
}


def write(path: Path, text: str = "x\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def make_suite(root: Path, skills=("alpha", "beta"), codex=("alpha",),
               antigravity=("alpha", "beta"), agents=("code-reviewer",)) -> Path:
    """A minimal suite tree with the canonical skills and three platform views."""
    for name in skills:
        write(root / "skills" / name / "SKILL.md", f"---\nname: {name}\n---\n")
    claude = root / "platforms/claude"
    write(claude / "CLAUDE.md")
    write(claude / "settings.json.example", json.dumps(SETTINGS_EXAMPLE))
    for name in agents:
        write(claude / "agents" / f"{name}.md")
    for platform, members in (("codex", codex), ("antigravity", antigravity)):
        view = root / "platforms" / platform
        write(view / "AGENTS.md")
        (view / "skills").mkdir(parents=True)
        for name in members:
            (view / "skills" / name).symlink_to(Path("../../../skills") / name)
    write(root / "platforms/antigravity/hooks.json", "{}")
    write(root / "platforms/antigravity/hooks/guard.py")
    return root


class Sandbox(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.suite = make_suite(base / "suite")
        self.home = base / "home"
        self.home.mkdir()
        self.data = base / "data/agent-suite"

    def active(self, harness: str) -> Path:
        return self.data / "active" / harness

    def describe(self, harness: str) -> ih.HarnessLayout:
        return ih.describe(harness, suite_root=self.suite,
                           active_root=self.active(harness), home=self.home)

    def destinations(self, layout: ih.HarnessLayout) -> dict[Path, ih.DesiredEntry]:
        return {e.destination: e for e in layout.entries}

    def materialize(self, layout: ih.HarnessLayout) -> None:
        """Stand in for the transaction: activate the suite and create each link."""
        active = self.active(layout.harness)
        if not active.is_symlink():
            active.parent.mkdir(parents=True, exist_ok=True)
            active.symlink_to(self.suite)
        for directory in layout.real_directories:
            directory.mkdir(parents=True, exist_ok=True)
        for entry in layout.entries:
            entry.destination.symlink_to(entry.link_target)


class ClaudeLayoutTest(Sandbox):
    def test_each_canonical_skill_links_individually_through_the_activation_path(self):
        entries = self.destinations(self.describe("claude"))
        skill = entries[self.home / ".claude/skills/alpha"]
        self.assertEqual(skill.link_target, self.active("claude") / "skills/alpha")
        self.assertEqual(skill.entry_type, ih.DIRECTORY_LINK)
        self.assertEqual(skill.source, self.suite / "skills/alpha")
        self.assertEqual(skill.real_ancestors,
                         (self.home / ".claude", self.home / ".claude/skills"))

    def test_each_agent_file_links_individually(self):
        entries = self.destinations(self.describe("claude"))
        agent = entries[self.home / ".claude/agents/code-reviewer.md"]
        self.assertEqual(agent.link_target,
                         self.active("claude") / "platforms/claude/agents/code-reviewer.md")
        self.assertEqual(agent.entry_type, ih.FILE_LINK)
        self.assertEqual(agent.real_ancestors,
                         (self.home / ".claude", self.home / ".claude/agents"))

    def test_claude_md_links_to_the_platform_index(self):
        entries = self.destinations(self.describe("claude"))
        index = entries[self.home / ".claude/CLAUDE.md"]
        self.assertEqual(index.link_target, self.active("claude") / "platforms/claude/CLAUDE.md")
        self.assertEqual(index.real_ancestors, (self.home / ".claude",))

    def test_membership_is_exactly_canonical_skills_agents_and_index(self):
        layout = self.describe("claude")
        self.assertEqual(sorted(str(e.destination.relative_to(self.home)) for e in layout.entries), [
            ".claude/CLAUDE.md",
            ".claude/agents/code-reviewer.md",
            ".claude/skills/alpha",
            ".claude/skills/beta",
        ])

    def test_skills_and_agents_directories_must_stay_real(self):
        layout = self.describe("claude")
        self.assertEqual(set(layout.real_directories), {
            self.home / ".claude", self.home / ".claude/skills", self.home / ".claude/agents"})

    def test_runtime_and_unknown_children_of_the_canonical_tree_are_excluded(self):
        write(self.suite / "skills/synced/gamma/SKILL.md")
        write(self.suite / "skills/.trash/old/SKILL.md")
        (self.suite / "skills/.trash/empty").mkdir()
        write(self.suite / "skills/README.txt")
        names = {e.destination.name for e in self.describe("claude").entries}
        self.assertEqual(names & {"synced", ".trash", "README.txt", "gamma"}, set())

    def test_runtime_skill_children_are_preserved_names(self):
        layout = self.describe("claude")
        skills = {d.path: d.preserved for d in layout.managed_directories}
        self.assertEqual(skills[self.home / ".claude/skills"], frozenset({"synced", ".trash"}))

    def test_settings_describe_seed_and_required_rules_as_data(self):
        settings = self.describe("claude").settings
        self.assertEqual(settings.destination, self.home / ".claude/settings.json")
        self.assertEqual(settings.seed_source, self.suite / "platforms/claude/settings.json.example")
        self.assertEqual(settings.required_deny, ("Read(./.env)", "Read(**/*.pem)"))
        self.assertEqual(settings.required_hooks,
                         (ih.HookRequirement("PostToolUse", "Write|Edit", "exit 0"),))

    def test_describing_writes_nothing(self):
        self.describe("claude")
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertFalse(self.data.exists())


class MixedPersonalDirectoryTest(Sandbox):
    """Installed links sit beside content Claude and the user write themselves."""

    def test_claude_writes_runtime_children_beside_linked_skills_and_agents(self):
        layout = self.describe("claude")
        self.materialize(layout)
        skills, agents = self.home / ".claude/skills", self.home / ".claude/agents"

        write(skills / "synced/gamma/SKILL.md", "synced\n")
        write(skills / ".trash/old/SKILL.md", "trashed\n")
        write(skills / "personal/SKILL.md", "mine\n")
        write(agents / "personal.md", "mine\n")

        self.assertFalse(skills.is_symlink())
        self.assertFalse(agents.is_symlink())
        self.assertFalse((self.suite / "skills/synced").exists())
        self.assertFalse((self.suite / "platforms/claude/agents/personal.md").exists())
        self.assertEqual((skills / "alpha/SKILL.md").read_text(), "---\nname: alpha\n---\n")
        self.assertEqual((skills / "alpha").resolve(), self.suite / "skills/alpha")
        self.assertEqual((agents / "code-reviewer.md").resolve(),
                         self.suite / "platforms/claude/agents/code-reviewer.md")
        # Describing again after Claude's writes changes nothing.
        self.assertEqual(self.describe("claude"), layout)

    def test_no_entry_claims_personal_or_runtime_children(self):
        claimed = {e.destination for e in self.describe("claude").entries}
        for personal in (".claude/skills/personal", ".claude/skills/synced",
                         ".claude/skills/.trash", ".claude/agents/personal.md",
                         ".claude/output-styles", ".claude/settings.json"):
            self.assertNotIn(self.home / personal, claimed)

    def test_codex_preserves_system_and_unrelated_skills(self):
        layout = self.describe("codex")
        claimed = {e.destination for e in layout.entries}
        self.assertNotIn(self.home / ".codex/skills/.system", claimed)
        self.assertNotIn(self.home / ".codex/skills/personal", claimed)
        skills = {d.path: d.preserved for d in layout.managed_directories}
        self.assertEqual(skills[self.home / ".codex/skills"], frozenset({".system"}))

    def test_antigravity_claims_four_entries_not_the_config_directory(self):
        layout = self.describe("antigravity")
        self.assertEqual(
            sorted(str(e.destination.relative_to(self.home)) for e in layout.entries),
            [".gemini/config/AGENTS.md", ".gemini/config/hooks",
             ".gemini/config/hooks.json", ".gemini/config/skills"])
        self.assertEqual(layout.real_directories,
                         (self.home / ".gemini", self.home / ".gemini/config"))


class CodexLayoutTest(Sandbox):
    def test_membership_follows_the_codex_view_not_the_canonical_tree(self):
        layout = self.describe("codex")
        self.assertEqual(sorted(str(e.destination.relative_to(self.home)) for e in layout.entries),
                         [".codex/AGENTS.md", ".codex/skills/alpha"])

    def test_skill_link_keeps_the_activation_path(self):
        entry = self.destinations(self.describe("codex"))[self.home / ".codex/skills/alpha"]
        self.assertEqual(entry.link_target,
                         self.active("codex") / "platforms/codex/skills/alpha")
        self.assertEqual(entry.real_ancestors, (self.home / ".codex", self.home / ".codex/skills"))

    def test_materialized_links_resolve_to_canonical_skills(self):
        layout = self.describe("codex")
        self.materialize(layout)
        self.assertEqual((self.home / ".codex/skills/alpha").resolve(),
                         self.suite / "skills/alpha")


class AntigravityLayoutTest(Sandbox):
    def test_entries_link_whole_platform_entries(self):
        entries = self.destinations(self.describe("antigravity"))
        types = {d.name: (e.entry_type, e.link_target) for d, e in entries.items()}
        view = self.active("antigravity") / "platforms/antigravity"
        self.assertEqual(types, {
            "AGENTS.md": (ih.FILE_LINK, view / "AGENTS.md"),
            "hooks": (ih.DIRECTORY_LINK, view / "hooks"),
            "hooks.json": (ih.FILE_LINK, view / "hooks.json"),
            "skills": (ih.DIRECTORY_LINK, view / "skills"),
        })


class IncompleteInventoryTest(Sandbox):
    """An inventory that cannot be read never yields zero members."""

    def assertRaisesInventory(self, harness: str) -> None:
        with self.assertRaises(ih.InventoryError):
            self.describe(harness)

    def test_missing_suite_root(self):
        self.suite = self.suite.parent / "absent"
        for harness in ih.HARNESSES:
            self.assertRaisesInventory(harness)

    def test_missing_canonical_skills_directory(self):
        (self.suite / "skills").rename(self.suite / "moved")
        self.assertRaisesInventory("claude")
        self.assertRaisesInventory("codex")

    def test_canonical_skill_directory_without_skill_md(self):
        (self.suite / "skills/drafts").mkdir()
        self.assertRaisesInventory("claude")

    def test_canonical_tree_with_no_skills(self):
        for name in ("alpha", "beta"):
            (self.suite / "skills" / name / "SKILL.md").unlink()
        self.assertRaisesInventory("claude")

    def test_unreadable_skills_directory(self):
        if os.geteuid() == 0:
            self.skipTest("root ignores directory permissions")
        skills = self.suite / "skills"
        skills.chmod(0o000)
        self.addCleanup(skills.chmod, 0o755)
        self.assertRaisesInventory("claude")

    def test_empty_codex_view(self):
        (self.suite / "platforms/codex/skills/alpha").unlink()
        self.assertRaisesInventory("codex")

    def test_missing_codex_view(self):
        (self.suite / "platforms/codex/skills/alpha").unlink()
        (self.suite / "platforms/codex/skills").rmdir()
        self.assertRaisesInventory("codex")

    def test_dangling_platform_skill_link(self):
        (self.suite / "platforms/codex/skills/ghost").symlink_to("../../../skills/ghost")
        self.assertRaisesInventory("codex")
        (self.suite / "platforms/antigravity/skills/ghost").symlink_to("../../../skills/ghost")
        self.assertRaisesInventory("antigravity")

    def test_real_directory_in_platform_view(self):
        write(self.suite / "platforms/codex/skills/forked/SKILL.md")
        self.assertRaisesInventory("codex")

    def test_platform_link_escaping_the_suite(self):
        outside = self.suite.parent / "outside"
        write(outside / "SKILL.md")
        (self.suite / "platforms/codex/skills/escape").symlink_to(outside)
        self.assertRaisesInventory("codex")

    def test_linked_canonical_skill(self):
        outside = self.suite.parent / "elsewhere"
        write(outside / "SKILL.md")
        (self.suite / "skills/linked").symlink_to(outside)
        self.assertRaisesInventory("claude")

    def test_codex_view_claiming_system(self):
        (self.suite / "platforms/codex/skills/.system").symlink_to("../../../skills/alpha")
        self.assertRaisesInventory("codex")

    def test_missing_agents(self):
        (self.suite / "platforms/claude/agents/code-reviewer.md").unlink()
        self.assertRaisesInventory("claude")

    def test_missing_index_documents(self):
        (self.suite / "platforms/claude/CLAUDE.md").unlink()
        self.assertRaisesInventory("claude")
        (self.suite / "platforms/codex/AGENTS.md").unlink()
        self.assertRaisesInventory("codex")

    def test_missing_antigravity_entry(self):
        (self.suite / "platforms/antigravity/hooks.json").unlink()
        self.assertRaisesInventory("antigravity")

    def test_empty_antigravity_hooks(self):
        (self.suite / "platforms/antigravity/hooks/guard.py").unlink()
        self.assertRaisesInventory("antigravity")

    def test_malformed_settings_example(self):
        write(self.suite / "platforms/claude/settings.json.example", "{not json")
        self.assertRaisesInventory("claude")

    def test_unknown_harness_is_an_argument_error(self):
        with self.assertRaises(ValueError):
            self.describe("cursor")


class RealSuiteTest(unittest.TestCase):
    """The repository's own tree produces a complete inventory for every harness."""

    def test_real_tree(self):
        home = Path("/nonexistent-home")
        layouts = {h: ih.describe(h, suite_root=REPO,
                                  active_root=Path("/data/agent-suite/active") / h, home=home)
                   for h in ih.HARNESSES}

        canonical = {d.name for d in (REPO / "skills").iterdir()
                     if d.is_dir() and (d / "SKILL.md").is_file()} - {"synced", ".trash"}
        claude_skills = {e.destination.name for e in layouts["claude"].entries
                         if e.destination.parent == home / ".claude/skills"}
        self.assertEqual(claude_skills, canonical)

        agents = {e.destination.name for e in layouts["claude"].entries
                  if e.destination.parent == home / ".claude/agents"}
        self.assertEqual(agents, {p.name for p in (REPO / "platforms/claude/agents").glob("*.md")})

        codex_skills = {e.destination.name for e in layouts["codex"].entries
                        if e.destination.parent == home / ".codex/skills"}
        self.assertEqual(codex_skills, {p.name for p in (REPO / "platforms/codex/skills").iterdir()})
        self.assertIn("architecture", codex_skills)
        self.assertNotIn("eval-triage", codex_skills)

        self.assertEqual(len(layouts["antigravity"].entries), 4)
        self.assertTrue(layouts["claude"].settings.required_deny)
        self.assertTrue(layouts["claude"].settings.required_hooks)


if __name__ == "__main__":
    unittest.main()
