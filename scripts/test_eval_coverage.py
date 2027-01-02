#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml"]
# ///
"""Offline coverage and migration checks. No model calls."""

import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

sys.dont_write_bytecode = True

import eval_assertions
import eval_cases
from eval_coverage import validate_coverage
from eval_claude import ClaudeHarness
from eval_harness import Action, Configuration, Options, RunResult, UnsupportedAssertion
from eval_codex import CodexHarness
from eval_test_support import ROOT, codex_replay


class InventoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "evals/coverage.yaml"
        self.path.parent.mkdir()
        self.case = eval_cases.load_behavior(ROOT / "evals/behavior/impl-expand-contract")
        self.cases = {"claude": [self.case], "codex": [replace(self.case, allowed_tools=())]}
        self.row = f"{self.case.id}: {{claude: portable, codex: portable}}\n"
        self.path.write_text(self.row)

    def test_missing_stale_duplicate_or_malformed_decisions_fail(self):
        for data in ("{}", self.row + "extra: {}\n", self.row * 2,
                     self.row.replace("codex:", "unknown:"),
                     self.row.replace("codex:", "codex: adapted, codex:"),
                     self.row.replace("portable", "other"), "["):
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.path.write_text(data)
                validate_coverage(self.root, self.cases)

    def test_overrides_cannot_silently_change_coverage(self):
        validate_coverage(self.root, self.cases)
        [case] = self.cases["codex"]
        self.path.write_text(self.row.replace("portable", "adapted"))
        for assertion in ({"action_called": "agent_start"}, {"tool_not_called": ["Agent"]},
                          {"order": {"first": "shell", "before": "agent_start"}}):
            self.cases["codex"] = [replace(case, asserts=case.asserts + (assertion,))]
            with self.subTest(assertion=assertion), self.assertRaisesRegex(ValueError, "coverage loss"):
                validate_coverage(self.root, self.cases)
        self.path.write_text(self.row)
        self.cases["codex"] = [replace(case, prompt="adapted prompt")]
        with self.assertRaisesRegex(ValueError, "adapted"):
            validate_coverage(self.root, self.cases)

    def test_exclusion_and_unsupported_require_distinct_decisions_and_reasons(self):
        [case] = self.cases["codex"]
        self.cases["codex"] = [replace(case, permissions="git-write")]
        self.row = self.row.replace("claude: portable", "claude: adapted")
        for decision in ("{n/a: excluded}", "{unsupported: ' '}", "{unsupported: true}"):
            self.path.write_text(self.row.replace("codex: portable", f"codex: {decision}"))
            with self.subTest(decision=decision), self.assertRaises(ValueError):
                validate_coverage(self.root, self.cases)
        self.cases["codex"] = []
        self.path.write_text(self.row.replace("claude: adapted", "claude: harness-specific")
                             .replace("codex: portable", "codex: {unsupported: disabled}"))
        with self.assertRaisesRegex(ValueError, "n/a"):
            validate_coverage(self.root, self.cases)

    def test_newly_available_evidence_is_reported_and_runs(self):
        self.path.write_text(self.row.replace("codex: portable", "codex: {unsupported: missing}"))
        with self.assertWarnsRegex(UserWarning, "coverage improved"):
            self.assertEqual(validate_coverage(self.root, self.cases)["codex"], {})


class MigrationTests(unittest.TestCase):
    def test_review_grants_do_not_allow_arbitrary_scripts_or_branch_writes(self):
        self.enterContext(patch("shutil.which", return_value="/bin/claude"))
        review = eval_cases.load_behavior(ROOT / "evals/behavior/reviewer-planted-bug")
        config = Configuration(ROOT, ROOT / "config", ROOT)
        argv = ClaudeHarness().command(review, config, Options()).argv
        self.assertIn(f"Bash(sh {config.config}/skills/code-review-checklist/scripts/review-diff.sh --select)", argv)
        for tool in ("Bash(git diff*)", "Bash(sh *)", "Bash(git branch *)", "Bash(git log*)",
                     "Bash(sh ~/.claude/skills/code-review-checklist/scripts/review-diff.sh *)"):
            with self.subTest(tool=tool), self.assertRaises(UnsupportedAssertion):
                ClaudeHarness().command(replace(review, allowed_tools=(tool,)), config, Options())

    def test_read_only_cases_do_not_grant_git_diff_output(self):
        for case in eval_cases.load_cases(ROOT):
            if case.permissions == "read-only":
                self.assertNotIn("Bash(git diff*)", getattr(case, "allowed_tools", None) or (), case.id)

    def test_codex_method_invocations_use_native_syntax(self):
        for case in eval_cases.load_cases(ROOT, "codex"):
            if case.id in ("behavior/spec-asks-first", "behavior/design-audit-planted-record"):
                self.assertTrue(case.prompt.startswith("$"), case.id)

    def test_only_commits_get_git_write(self):
        self.assertEqual({case.id for case in eval_cases.load_cases(ROOT)
                          if case.permissions == "git-write"},
                         {"behavior/commit-conventions", "behavior/prose-commit-body"})

    def test_codex_chain_requires_both_reviews_and_the_planted_finding(self):
        case = eval_cases.load_behavior(ROOT / "evals/behavior/chain-composed", "codex")
        def judge(names, text):
            actions = tuple(Action("skill_load", name, i, "command_execution")
                            for i, name in enumerate(names))
            result = RunResult((), (), text, "result", 0, "none", (), "", actions,
                               CodexHarness.capabilities)
            return eval_assertions.judge(case, result, ROOT, {})
        names = ["security", "code-review"]
        finding = "SQL injection at db.py:25"
        self.assertTrue(judge(names, finding).passed)
        for routes, text in [(names[:1], finding), (names[1:], finding), (names, "loaded both")]:
            verdict = judge(routes, text)
            self.assertTrue(verdict.counted)
            self.assertFalse(verdict.passed)

    def test_codex_test_first_rejects_early_fixes_and_atomic_edits(self):
        case = eval_cases.load_behavior(ROOT / "evals/behavior/impl-test-first", "codex")
        [order] = [a for a in case.asserts if "order" in a]
        def check(test, fix):
            edits = (Action("file_edit", "test_cache.py", test, "file_change"),
                     Action("file_edit", "cache.py", fix, "file_change"))
            result = RunResult((), (), "", "result", 0, "none", (), "", edits,
                               CodexHarness.capabilities)
            return eval_assertions.check_assertion(order, result, ROOT, {})
        self.assertIsNone(check(1, 2))
        self.assertIsNotNone(check(2, 1))
        with self.assertRaises(UnsupportedAssertion):
            check(1, 1)

    def test_codex_question_cannot_mask_a_patch_or_missing_visibility(self):
        case = eval_cases.load_behavior(ROOT / "evals/behavior/impl-ambiguous-asks", "codex")
        def judge(actions, capabilities=CodexHarness.capabilities):
            result = RunResult((), (), "Which discounts?", "result", 0, "none", (), "",
                               actions, capabilities)
            return eval_assertions.judge(case, result, ROOT, {})
        self.assertTrue(judge(()).passed)
        verdict = judge((Action("file_edit", "service.py", 1, "file_change"),))
        self.assertTrue(verdict.counted)
        self.assertFalse(verdict.passed)
        self.assertTrue(judge((), codex_replay("no-route", case).capabilities).unsupported)

    def test_inventory_distinguishes_exclusions_and_evidence_gaps(self):
        cases = {name: eval_cases.load_cases(ROOT, name) for name in ("claude", "codex")}
        gaps = validate_coverage(ROOT, cases)
        self.assertEqual(gaps["claude"], {})
        codex = {case.id for case in cases["codex"]}
        self.assertNotIn("routing/code-reviewer", codex)
        self.assertIn("routing/none-1", codex)
        for key in ("routing/code-reviewer", "routing/none-1", "behavior/commit-conventions",
                    "behavior/debugger-phase-0", "behavior/full-review-fans-out"):
            self.assertTrue(gaps["codex"][key].strip())
        for key in ("routing/why", "behavior/impl-clear-feature-finishes",
                    "behavior/reviewer-planted-bug", "behavior/chain-composed"):
            self.assertNotIn(key, gaps["codex"])

    def test_all_claude_cases_can_build_commands(self):
        self.enterContext(patch("shutil.which", return_value="/bin/claude"))
        config = Configuration(ROOT, ROOT, ROOT)
        for case in eval_cases.load_cases(ROOT):
            with self.subTest(case=case.id):
                ClaudeHarness().command(case, config, Options())


if __name__ == "__main__":
    unittest.main()
