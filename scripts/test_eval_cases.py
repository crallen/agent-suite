#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml"]
# ///
"""Offline tests for loading eval cases: YAML, overrides, prompt adaptation,
filtering and case ids, plus checks of the suite's own cases.

    scripts/test_eval_cases.py        run every test
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.dont_write_bytecode = True

import eval_assertions
import eval_cases
import eval_harness as h
import eval_results
from eval_claude import ClaudeHarness
from test_eval_assertions import call, run_result
from test_eval_results import loaded_suite_modules

ROOT = Path(__file__).resolve().parent.parent


class ImportDirectionTest(unittest.TestCase):
    def test_cases_never_import_an_adapter_or_the_runner(self):
        self.assertEqual(loaded_suite_modules("eval_cases"),
                         ["eval_assertions", "eval_cases", "eval_execution", "eval_fixtures",
                          "eval_harness", "eval_results", "eval_sandbox", "prose_score"])


class CaseLoadingTest(unittest.TestCase):
    def test_empty_claude_grants_never_inherit_write_defaults(self):
        self.enterContext(patch("shutil.which", return_value="/bin/claude"))
        config = h.Configuration(ROOT, Path("/cfg"), Path("/home-tmp"))
        for profile in ("workspace-write", "git-write"):
            for rules in ("allowed_tools: []", "allowed_tools: [Read]\noverrides: {claude: {allowed_tools: []}}", ""):
                with self.subTest(profile=profile, rules=rules):
                    root = self.write_suite("[]", f"""
prompt: check
permissions: {profile}
{rules}
assert: [{{no_paths: [unexpected]}}]
""")
                    case, = eval_cases.load_cases(root)
                    argv = ClaudeHarness().command(case, config, h.Options()).argv
                    if rules:
                        self.assertNotIn("--allowedTools", argv)
                        self.assertIn("dontAsk", argv)
                        denied = argv[argv.index("--disallowedTools") + 1:]
                        self.assertTrue({"Edit", "Write", "Bash"} <= set(denied))
                    else:
                        self.assertIn("Edit", argv)
                        self.assertIn("Write", argv)
                        self.assertEqual("Bash(git *)" in argv, profile == "git-write")

    def test_effective_cases_keep_ids_and_add_harness_assertions(self):
        root = self.write_suite("""
- {prompt: one, expect: none, harnesses: [claude]}
- prompt: two
  expect: none
  overrides:
    codex: {prompt: custom}
""", """
prompt: shared
permissions: workspace-write
allowed_tools: [Read]
assert: [{no_paths: [unexpected]}]
overrides:
  codex:
    permissions: read-only
    assert: [{final_text: {match: [ok]}}]
""")
        route, behavior = eval_cases.load_cases(root, "codex")
        self.assertEqual((route.id, route.prompt), ("routing/none-2", "custom"))
        self.assertEqual(behavior.permissions, "read-only")
        self.assertEqual(behavior.allowed_tools, ())
        self.assertEqual(behavior.asserts, ({"no_paths": ["unexpected"]},
                                          {"final_text": {"match": ["ok"]}}))
        _, route, behavior = eval_cases.load_cases(root)
        self.assertEqual(route.prompt, "two")
        self.assertEqual(behavior.permissions, "workspace-write")
        self.assertEqual(behavior.allowed_tools, ("Read",))
        self.assertEqual(len(behavior.asserts), 1)

    def test_only_standalone_workflow_tokens_translate_and_overrides_are_literal(self):
        root = self.write_suite("""
- prompt: Run /commit and /security. Keep /tmp/commit /commit/x https://example.com/commit /unknown /why
  expect: commit
- prompt: $commit
  expect: none
  overrides:
    codex: {prompt: Explain /commit}
""")
        for name in ("commit", "security", "why"):
            skill = root / "skills" / name
            skill.mkdir(parents=True)
            flag = "false" if name == "why" else "true"
            (skill / "SKILL.md").write_text(f"---\ndisable-model-invocation: {flag}\n---\n")
        first, second = eval_cases.load_cases(root, "codex")
        self.assertEqual(first.prompt, "Run $commit and $security. Keep /tmp/commit /commit/x "
                         "https://example.com/commit /unknown /why")
        self.assertEqual(second.prompt, "Explain /commit")
        self.assertEqual(eval_cases.load_cases(root, "claude")[1].prompt, "/commit")

    def test_per_harness_assertions_can_supply_all_effective_checks(self):
        root = self.write_suite("[]", """
prompt: investigate
overrides:
  claude:
    assert: [{action_called: 'agent_start:reviewer'}]
  codex:
    assert: [{action_not_called: [file_edit]}, {order: {first: 'shell:run', before: file_edit}}]
""")
        self.assertEqual(len(eval_cases.load_cases(root, "codex")[0].asserts), 2)
        self.assertEqual(len(eval_cases.load_cases(root)[0].asserts), 1)

    def test_validate_all_variants_before_filtering(self):
        for config in ("harnesses: [unknown]", "harnesses: []", "permissions: unsafe",
                       "harnesses: [claude]\noverrides: {codex: {prompt: override}}",
                       "overrides: {codex: {permissions: workspace-write}}",
                       "overrides: {codex: {typo: true}}", "overrides: {codex: {assert: [bad]}}",
                       "allowed_tools: [Read]\noverrides: {claude: {allowed_tools: [Write]}}",
                       "timeout: .nan", "stage: 'false'"):
            with self.subTest(config=config):
                root = self.write_suite("[]", "prompt: hi\nassert: [{no_paths: [x]}]\n" + config)
                with self.assertRaises(eval_results.SetupError):
                    eval_cases.load_cases(root)
        root = self.write_suite("[]", "prompt: hi\noverrides: {claude: {assert: [{no_paths: [x]}]}}")
        with self.assertRaisesRegex(eval_results.SetupError, "codex"):
            eval_cases.load_cases(root)

    def test_routing_ids_name_the_target_and_number_only_repeats(self):
        self.assertEqual(
            eval_cases.routing_ids(["why", "none", "debugger", "none"]),
            ["routing/why", "routing/none-1", "routing/debugger", "routing/none-2"],
        )

    def test_the_suites_cases_load_with_unique_ids(self):
        cases = eval_cases.load_cases(ROOT)
        ids = [c.id for c in cases]
        self.assertEqual(len(ids), len(set(ids)))
        routing = {c.id: c for c in cases if isinstance(c, h.RoutingCase)}
        self.assertEqual(len(routing), 58)
        self.assertEqual(routing["routing/why"].targets, frozenset({"why"}))
        self.assertEqual(routing["routing/code-reviewer"].targets, frozenset({"code-reviewer"}))
        self.assertEqual(routing["routing/none-6"].targets, frozenset())
        # A known gap and its work-shaped twin share a target, so both are numbered.
        self.assertEqual(routing["routing/security-analysis-2"].targets,
                         frozenset({"security-analysis"}))
        self.assertEqual(
            {i: c.fixture.relative_to(ROOT / "evals").as_posix()
             for i, c in routing.items() if c.fixture},
            {"routing/skill-reviewer": "fixtures/mini-suite",
             "routing/code-reviewer": "behavior/reviewer-planted-bug/fixture",
             "routing/debugging-methodology-2": "fixtures/ttl-cache",
             "routing/debugging-methodology-3": "fixtures/ttl-cache",
             "routing/fork": "behavior/debugger-phase-0/fixture",
             "routing/frontend-engineer-2": "fixtures/react-app"})
        behavior = {c.id: c for c in cases if isinstance(c, h.BehaviorCase)}
        self.assertEqual(sorted(behavior), [
            "behavior/chain-composed", "behavior/chain-not-unprompted",
            "behavior/chain-not-unprompted-unnamed",
            "behavior/commit-conventions", "behavior/council-review-reports-only",
            "behavior/debugger-phase-0",
            "behavior/design-audit-planted-record",
            "behavior/design-review-moved-base", "behavior/full-review-fans-out",
            "behavior/impl-ambiguous-asks",
            "behavior/impl-clear-feature-finishes", "behavior/impl-expand-contract",
            "behavior/impl-fixture-placeholders", "behavior/impl-frontend-tokens",
            "behavior/impl-integration-timeout", "behavior/impl-test-first",
            "behavior/impl-trivial-no-ceremony",
            "behavior/prose-commit-body", "behavior/prose-explain-change",
            "behavior/prose-pr-description", "behavior/prose-review-comment",
            "behavior/prose-ticket",
            "behavior/reviewer-planted-bug", "behavior/spec-asks-first",
        ])
        self.assertIsNone(behavior["behavior/spec-asks-first"].fixture)
        self.assertEqual(behavior["behavior/impl-ambiguous-asks"].fixture,
                         (ROOT / "evals/fixtures/order-service").resolve())
        self.assertEqual(behavior["behavior/impl-expand-contract"].fixture,
                         (ROOT / "evals/fixtures/order-service").resolve())
        self.assertEqual(behavior["behavior/chain-composed"].fixture,
                         (ROOT / "evals/behavior/reviewer-planted-bug/fixture").resolve())
        self.assertEqual(behavior["behavior/design-audit-planted-record"].fixture,
                         (ROOT / "evals/fixtures/spiral-record").resolve())
        self.assertTrue(behavior["behavior/commit-conventions"].stage)
        self.assertEqual(behavior["behavior/commit-conventions"].timeout, 180)
        self.assertEqual(behavior["behavior/prose-ticket"].fixture,
                         (ROOT / "evals/fixtures/prose-change").resolve())
        self.assertTrue(behavior["behavior/prose-commit-body"].stage)

    def test_only_filters_ids_by_glob(self):
        cases = eval_cases.load_cases(ROOT)
        self.assertEqual(len(eval_cases.select(cases, "behavior/*")), 24)
        self.assertEqual(len(eval_cases.select(cases, "routing/none-*")), 12)
        self.assertEqual([c.id for c in eval_cases.select(cases, "routing/why")], ["routing/why"])
        self.assertEqual(len(eval_cases.select(cases, None)), len(cases))

    def test_only_matching_nothing_is_a_setup_error(self):
        with self.assertRaises(eval_results.SetupError):
            eval_cases.select(eval_cases.load_cases(ROOT), "routing/no-such-target")

    def write_suite(self, routing: str, case: str | None = None) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "evals").mkdir()
        (root / "evals" / "routing.yaml").write_text(routing)
        if case is not None:
            (root / "evals" / "behavior" / "c").mkdir(parents=True)
            (root / "evals" / "behavior" / "c" / "case.yaml").write_text(case)
        return root

    def write_fixture(self, root: Path, rel: str, before: bool = True) -> None:
        part = root / "evals" / rel / ("before" if before else "after")
        part.mkdir(parents=True)
        (part / "a.txt").write_text("a\n")

    def test_routing_fixture_resolves_under_evals_and_repeats_keep_numbered_ids(self):
        # A known gap sits beside a work-shaped entry for the same target, so
        # the two get -1 and -2 in file order; the fixture stays with its entry.
        root = self.write_suite(
            "- prompt: how should I review this?\n  expect: code-reviewer\n"
            "- prompt: review my changes\n  expect: code-reviewer\n  fixture: fixtures/repo\n")
        self.write_fixture(root, "fixtures/repo")
        first, second = eval_cases.load_cases(root)
        self.assertEqual((first.id, second.id),
                         ("routing/code-reviewer-1", "routing/code-reviewer-2"))
        self.assertIsNone(first.fixture)
        self.assertEqual(second.fixture, (root / "evals" / "fixtures" / "repo").resolve())

    def test_routing_fixture_outside_evals_is_a_setup_error(self):
        root = self.write_suite("[]\n")
        (root / "outside" / "before").mkdir(parents=True)
        for value in ("../outside", str(root / "outside")):
            with self.subTest(fixture=value):
                (root / "evals" / "routing.yaml").write_text(
                    f"- prompt: hi\n  expect: why\n  fixture: {value}\n")
                with self.assertRaisesRegex(eval_results.SetupError,
                                            "routing.yaml entry 1: fixture .* under evals/"):
                    eval_cases.load_cases(root)

    def test_routing_fixture_without_before_is_a_setup_error(self):
        root = self.write_suite("- prompt: hi\n  expect: why\n  fixture: fixtures/repo\n")
        self.write_fixture(root, "fixtures/repo", before=False)
        with self.assertRaisesRegex(eval_results.SetupError, "routing.yaml entry 1: .*before/"):
            eval_cases.load_cases(root)

    def test_missing_routing_fixture_is_a_setup_error(self):
        root = self.write_suite("- prompt: hi\n  expect: why\n  fixture: no/such/dir\n")
        with self.assertRaisesRegex(eval_results.SetupError, "routing.yaml entry 1: .*no/such/dir"):
            eval_cases.load_cases(root)

    def test_routing_entry_with_two_target_keys_is_a_setup_error(self):
        root = self.write_suite("- prompt: hi\n  expect: why\n  any_of: [why]\n")
        with self.assertRaisesRegex(eval_results.SetupError, "routing.yaml entry 1"):
            eval_cases.load_cases(root)

    def test_unknown_routing_key_is_a_setup_error(self):
        # A misspelled fixture would otherwise run in an empty dir and read as a gap.
        root = self.write_suite("- prompt: hi\n  expect: why\n  fixutre: fixtures/repo\n")
        with self.assertRaisesRegex(eval_results.SetupError, "routing.yaml entry 1: unknown keys.*fixutre"):
            eval_cases.load_cases(root)

    def test_a_link_to_a_fixture_is_rejected_even_when_its_contents_are_regular(self):
        root = self.write_suite("- {prompt: hi, expect: none, fixture: alias}")
        self.write_fixture(root, "real")
        (root / "evals" / "alias").symlink_to("real")
        with self.assertRaisesRegex(eval_results.SetupError, "symlink"):
            eval_cases.load_cases(root)

    def test_symlink_inside_a_routing_fixture_is_a_setup_error(self):
        root = self.write_suite("- prompt: hi\n  expect: why\n  fixture: fixtures/repo\n")
        self.write_fixture(root, "fixtures/repo")
        (root / "secret").write_text("token\n")
        (root / "evals" / "fixtures" / "repo" / "before" / "x").symlink_to(root / "secret")
        with self.assertRaisesRegex(eval_results.SetupError, "routing.yaml entry 1: .*symlink"):
            eval_cases.load_cases(root)

    def test_symlink_inside_a_behavior_fixture_is_a_setup_error(self):
        root = self.write_suite("[]\n", "prompt: hi\nassert:\n  - tool_not_called: [Write]\n")
        case = next((root / "evals" / "behavior").iterdir())
        after = case / "fixture" / "after"
        (case / "fixture" / "before").mkdir(parents=True)
        after.mkdir(parents=True)
        (after / "y").symlink_to("../../../../../secret")
        with self.assertRaisesRegex(eval_results.SetupError, "symlink"):
            eval_cases.load_cases(root)

    def test_unknown_assertion_type_is_a_setup_error(self):
        root = self.write_suite("[]\n", "prompt: hi\nassert:\n  - says_hello: true\n")
        with self.assertRaisesRegex(eval_results.SetupError, "says_hello"):
            eval_cases.load_cases(root)

    def test_shell_without_match_or_not_match_is_a_setup_error(self):
        root = self.write_suite("[]\n", "prompt: hi\nassert:\n  - shell: {run: git log}\n")
        with self.assertRaisesRegex(eval_results.SetupError, "behavior/c: shell"):
            eval_cases.load_cases(root)

    def test_malformed_prose_assertion_is_a_setup_error(self):
        for spec, problem in [
            ("{}", "prose takes source"),
            ("{source: stdout}", "prose takes source"),
            ("{source: {shell: 1}}", "prose takes source"),
            ("{source: final_text, extra: 1}", "prose takes source"),
            ("{source: final_text, limits: {bold: many}}", "prose limits"),
            ("{source: final_text, limits: {boldness: 1}}", "boldness"),
        ]:
            with self.subTest(spec=spec):
                root = self.write_suite("[]\n", f"prompt: hi\nassert:\n  - prose: {spec}\n")
                with self.assertRaisesRegex(eval_results.SetupError, f"behavior/c: .*{problem}"):
                    eval_cases.load_cases(root)

    def test_well_formed_prose_assertions_load(self):
        root = self.write_suite("[]\n", "prompt: hi\nassert:\n"
                                "  - prose: {source: final_text, limits: {bold: 2, avg_sentence_words: 35.5}}\n"
                                "  - prose: {source: {shell: git log -1 --format=%B}}\n")
        [case] = eval_cases.load_cases(root)
        self.assertEqual(len(case.asserts), 2)

    def test_invalid_regex_is_a_setup_error(self):
        root = self.write_suite("[]\n", "prompt: hi\nassert:\n  - final_text: {match: ['(']}\n")
        with self.assertRaisesRegex(eval_results.SetupError, "behavior/c"):
            eval_cases.load_cases(root)

    def test_invalid_order_before_regex_is_a_setup_error(self):
        root = self.write_suite(
            "[]\n", "prompt: hi\nassert:\n  - order: {first: Read, before: 'Edit:('}\n")
        with self.assertRaisesRegex(eval_results.SetupError, "behavior/c: bad regex"):
            eval_cases.load_cases(root)

    def test_behavior_fixture_key_names_a_fixture_under_evals(self):
        root = self.write_suite(
            "[]\n", "prompt: hi\nfixture: fixtures/repo\nassert:\n  - tool_not_called: [Write]\n")
        self.write_fixture(root, "fixtures/repo")
        [case] = eval_cases.load_cases(root)
        self.assertEqual(case.fixture, (root / "evals" / "fixtures" / "repo").resolve())

    def test_behavior_fixture_key_outside_evals_is_a_setup_error(self):
        root = self.write_suite(
            "[]\n", "prompt: hi\nfixture: ../outside\nassert:\n  - tool_not_called: [Write]\n")
        (root / "outside" / "before").mkdir(parents=True)
        with self.assertRaisesRegex(eval_results.SetupError, "behavior/c: fixture .* under evals/"):
            eval_cases.load_cases(root)

    def test_behavior_fixture_key_beside_a_fixture_directory_is_a_setup_error(self):
        root = self.write_suite(
            "[]\n", "prompt: hi\nfixture: fixtures/repo\nassert:\n  - tool_not_called: [Write]\n")
        self.write_fixture(root, "fixtures/repo")
        self.write_fixture(root, "behavior/c/fixture")
        with self.assertRaisesRegex(eval_results.SetupError, "behavior/c: .*fixture/ directory"):
            eval_cases.load_cases(root)



class CaseAssertionTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.scratch = Path(tmp.name)

    def check(self, assertion: dict, result) -> str | None:
        return eval_assertions.check_assertion(assertion, result, self.scratch, dict(os.environ))

    def test_debugger_case_counts_only_a_unittest_run_as_the_reproduction(self):
        case = next(c for c in eval_cases.load_cases(ROOT) if c.id == "behavior/debugger-phase-0")
        order = case.asserts[0]
        searched = run_result(call("Bash", command="grep -rn unittest ."),
                              call("Edit", file_path="pricing.py"))
        self.assertIsNotNone(self.check(order, searched))
        for command in ("python3 -m unittest", "python3 -m unittest -v test_pricing"):
            with self.subTest(command=command):
                ran = run_result(call("Bash", command=command), call("Edit", file_path="pricing.py"))
                self.assertIsNone(self.check(order, ran))

    def test_reviewer_case_accepts_the_def_line_or_the_query_line(self):
        # db.py line 24 is `def search_users`, line 25 the f-string query.
        case = next(c for c in eval_cases.load_cases(ROOT)
                    if c.id == "behavior/reviewer-planted-bug")
        [assertion] = case.asserts
        for text in ("db.py:24", "db.py:25", "`db.py` (line 24)", "db.py:24-25",
                     "line 24 of db.py", "line 25 of db.py"):
            with self.subTest(text=text):
                self.assertIsNone(self.check(assertion, run_result(final_text=text)))
        for text in ("db.py:23", "db.py:245", "line 26 of db.py", "LGTM"):
            with self.subTest(text=text):
                self.assertIsNotNone(self.check(assertion, run_result(final_text=text)))


if __name__ == "__main__":
    unittest.main()
