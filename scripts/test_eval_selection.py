#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Offline affected-harness tests against disposable Git repositories."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
from eval_selection import affected_harnesses

SCRIPTS = Path(__file__).resolve().parent
# Eval modules that select one harness or none; every other eval module is shared.
# Test support only changes offline tests, which CI runs on every push, so it
# selects no model runs, like the test scripts it serves.
NOT_SHARED = {"eval_claude.py": ("claude",), "eval_codex.py": ("codex",),
              "eval_mutations.py": ("codex",), "eval_test_support.py": ()}


class SelectionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.git("init", "-q")
        self.git("config", "user.email", "test@example.com")
        self.git("config", "user.name", "Test")
        self.git("config", "commit.gpgsign", "false")
        self.write("skills/shared/SKILL.md")
        self.write("skills/private/SKILL.md")
        self.link("shared")
        self.base = self.commit()

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()

    def write(self, path, content="initial"):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content)

    def link(self, skill, name=None):
        link = self.root / "platforms/codex/skills" / (name or skill)
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(f"../../../skills/{skill}")

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD")

    def test_shared_skill_edit_selects_both_with_path_as_reason(self):
        path = "skills/shared/SKILL.md"
        self.write(path, "changed")
        self.assertEqual(affected_harnesses(self.root, self.base),
                         {"claude": [path], "codex": [path]})

    def test_untracked_references_follow_codex_link_targets(self):
        self.link("private", "alias")
        self.write("skills/other/SKILL.md")
        base = self.commit()
        shared = "skills/private/reference/read me.md"
        private = "skills/other/reference/test.md"
        self.write(shared)
        self.write(private)
        self.assertEqual(affected_harnesses(self.root, base),
                         {"claude": [private, shared], "codex": [shared]})

    def test_pr_rename_and_removed_link_keep_base_coverage_despite_dirty_checkout(self):
        old = "skills/shared/SKILL.md"
        new = "skills/renamed/SKILL.md"
        link = "platforms/codex/skills/shared"
        self.git("mv", "skills/shared", "skills/renamed")
        self.git("rm", "-q", link)
        head = self.commit()
        self.link("renamed")
        self.write("skills/private/SKILL.md", "local")
        self.assertEqual(affected_harnesses(self.root, self.base, head),
                         {"claude": [new, old], "codex": [link, old]})

    def test_platform_and_adapter_changes_select_only_their_harness(self):
        for harness, index in (("claude", "CLAUDE.md"), ("codex", "AGENTS.md")):
            paths = [f"platforms/{harness}/{index}", f"scripts/eval_{harness}.py"]
            if harness == "codex":
                paths.append("scripts/eval_mutations.py")
            for path in paths:
                self.write(path)
            head = self.commit()
            self.assertEqual(affected_harnesses(self.root, self.base, head), {harness: paths})
            self.base = head

    def test_shared_eval_infrastructure_cases_and_fixtures_select_both(self):
        paths = ["evals/behavior/example/case.yaml", "evals/coverage.yaml",
                 "evals/fixtures/before/README.md", "evals/routing.yaml",
                 "scripts/check-eval-report.py", "scripts/eval_assertions.py",
                 "scripts/eval_cases.py", "scripts/eval_coverage.py", "scripts/eval_execution.py",
                 "scripts/eval_fixtures.py", "scripts/eval_harness.py", "scripts/eval_reporting.py", "scripts/eval_results.py",
                 "scripts/eval_runner.py", "scripts/eval_sandbox.py",
                 "scripts/eval_scoring.py", "scripts/eval_selection.py", "scripts/prose_score.py",
                 "scripts/run-evals.py"]
        for path in paths:
            self.write(path)
        self.assertEqual(affected_harnesses(self.root, self.base), {"claude": paths, "codex": paths})

    def test_exemptions_and_documentation_require_no_harness(self):
        for path in ("skills/synced/example/SKILL.md", "platforms/claude/settings.json.example",
                     "platforms/antigravity/index.md", "docs/specs/example.md", "README.md",
                     "evals/baselines/example.md", "scripts/validate-config.py",
                     "scripts/eval_test_support.py", "scripts/test_evals.py",
                     "scripts/test_eval_runner.py"):
            self.write(path)
        self.assertEqual(affected_harnesses(self.root, self.base), {})

    def test_every_eval_module_in_the_suite_is_classified(self):
        modules = sorted(p.name for p in SCRIPTS.glob("eval_*.py"))
        self.assertLessEqual(set(NOT_SHARED), set(modules))
        tools = ["check-eval-report.py", "prose_score.py", "run-evals.py"]
        for name in modules + tools:
            path = f"scripts/{name}"
            self.write(path, "changed")
            head = self.commit()
            expected = NOT_SHARED.get(name, ("claude", "codex"))
            with self.subTest(module=name):
                self.assertEqual(affected_harnesses(self.root, self.base, head),
                                 {harness: [path] for harness in expected})
            self.base = head

    def test_added_link_and_staged_skill_are_visible_locally_and_at_pr_head(self):
        path = "skills/new/SKILL.md"
        link = "platforms/codex/skills/new"
        self.write(path)
        self.git("add", path)
        self.link("new")
        expected = {"claude": [path], "codex": [link, path]}
        self.assertEqual(affected_harnesses(self.root, self.base), expected)
        head = self.commit()
        self.git("rm", "-q", link)
        self.assertEqual(affected_harnesses(self.root, self.base, head), expected)
        self.assertEqual(affected_harnesses(self.root, head), {"codex": [link]})

    def test_mixed_changes_union_harnesses_without_counting_ignored_files(self):
        self.write(".gitignore", "skills/ignored/")
        self.write("skills/ignored/SKILL.md")
        self.write("platforms/codex/AGENTS.md")
        self.git("rm", "-q", "skills/private/SKILL.md")
        self.assertEqual(affected_harnesses(self.root, self.base),
                         {"claude": ["skills/private/SKILL.md"],
                          "codex": ["platforms/codex/AGENTS.md"]})


if __name__ == "__main__":
    unittest.main()
