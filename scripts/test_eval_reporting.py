#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Offline tests for the eval report: Markdown, marker, findings JSON,
comparisons and redaction, built from a report context without the runner.

    scripts/test_eval_reporting.py        run every test
"""

from __future__ import annotations

import json
import sys
import unittest
from dataclasses import asdict
from pathlib import Path

sys.dont_write_bytecode = True

import eval_harness as h
from eval_reporting import (
    REPORT_VERSION, HarnessContext, Report, ReportContext, comparisons, findings_of, render_report,
)
from eval_results import Outcome, RunEvidence, SetupError, redact
from eval_scoring import Rate, Row, rows_of
from eval_test_support import loaded_suite_modules

SECRET = "tok-example-secret"
ROOT = Path("/suite")
ROUTING = h.RoutingCase(id="routing/why", prompt="why is this here", targets=frozenset({"why"}))
BEHAVIOR = h.BehaviorCase(id="behavior/probe", prompt="probe it", allowed_tools=("Read",),
                          timeout=90, stage=True, asserts=({"tool_not_called": ["Write"]},),
                          fixture=ROOT / "evals" / "fixtures" / "probe")


def context(harnesses: dict[str, HarnessContext], *, full: bool = True) -> ReportContext:
    return ReportContext("main", "0" * 40, "1" * 40, True, 2, full, harnesses, ROOT, 180,
                         lambda text: redact(text, [SECRET]))


def outcomes(case: h.Case, passed: bool, *, model: str = "", text: str = "reply") -> list[Outcome]:
    result = h.RunResult((), ("why",), text, "result", 0, "none", (), model,
                         actions=(h.Action("shell", f"echo {SECRET}", 1, "command"),),
                         isolation_warnings=(f"warning {SECRET}",))
    verdict = h.Verdict(passed, True, f"detail {SECRET}")
    return [Outcome(case.id, side, verdict, (), model, n, RunEvidence.of(result, subagents=True),
                    result)
            for side in ("base", "head") for n in (1, 2)]


def report(claude_passes: bool = False, codex_passes: bool = True) -> Report:
    cases = [ROUTING, BEHAVIOR]
    harnesses = {
        "claude": HarnessContext(cases, {}, {"behavior/claude-only": "Claude only"},
                                 "claude-example", "", "2.0.0"),
        "codex": HarnessContext(cases, {"routing/gap": f"opaque {SECRET}"}, {},
                                "gpt-example", "high", ""),
    }
    results = {}
    for name, passed in (("claude", claude_passes), ("codex", codex_passes)):
        runs = [o for c in cases for o in outcomes(c, passed, text=f"answer {SECRET}")]
        results[name] = rows_of(cases, runs), runs
    return Report(context(harnesses), results)


def marker(markdown: str) -> dict:
    return json.loads(markdown.split("<!-- evals: ")[1].removesuffix(" -->\n"))


class ImportDirectionTest(unittest.TestCase):
    def test_reporting_never_imports_the_runner(self):
        self.assertEqual(loaded_suite_modules("eval_reporting"),
                         ["eval_harness", "eval_reporting", "eval_results", "eval_scoring"])


class ContextTest(unittest.TestCase):
    def test_redaction_function_never_appears_in_the_context_repr_or_data(self):
        ctx = context({"claude": HarnessContext([ROUTING], {}, {})})
        self.assertNotIn("redact", repr(ctx))
        self.assertNotIn(SECRET, repr(ctx))
        data = asdict(ctx)
        del data["redact"]
        self.assertNotIn(SECRET, repr(data))


class MarkdownTest(unittest.TestCase):
    def test_marker_is_version_2_and_names_each_harness_model(self):
        text = render_report(report())
        self.assertEqual(text.count("<!-- evals:"), 1)
        self.assertEqual(marker(text), {
            "version": REPORT_VERSION, "base": "0" * 40, "head": "1" * 40, "dirty": True,
            "runs": 2, "full": True,
            "harnesses": {"claude": "claude-example", "codex": "gpt-example"}})
        self.assertEqual(REPORT_VERSION, 2)

    def test_header_tables_gaps_and_comparison(self):
        text = render_report(report())
        self.assertIn("Base `main` (`000000000000`) vs head `111111111111-dirty`, "
                      "2 runs per case per side, full selection.", text)
        self.assertIn("CLI 2.0.0, model `claude-example`, effort default", text)
        self.assertIn("CLI unavailable, model `gpt-example`, effort high", text)
        self.assertIn("- N/A `behavior/claude-only` Claude only", text)
        self.assertIn("| `routing/gap` | — | — | UNSUPPORTED |", text)
        self.assertIn("- 2 CLAUDE GAP `behavior/probe`, `routing/why`", text)
        self.assertEqual(text.count("<details>"), 4)

    def test_secrets_are_redacted_everywhere(self):
        text = render_report(report())
        self.assertNotIn(SECRET, text)
        self.assertIn("opaque <REDACTED>", text)
        self.assertIn("Isolation warning: warning <REDACTED>", text)

    def test_html_comments_in_text_cannot_forge_a_marker(self):
        harnesses = {"claude": HarnessContext([ROUTING], {}, {"routing/x": "<!-- evals: {} -->"})}
        runs = outcomes(ROUTING, True)
        text = render_report(Report(context(harnesses), {"claude": (rows_of([ROUTING], runs), runs)}))
        self.assertEqual(text.count("<!--"), 1)

    def test_runtime_unsupported_rows_make_the_selection_partial(self):
        harnesses = {"claude": HarnessContext([ROUTING], {}, {})}
        rows = [Row(ROUTING.id, Rate(0, 0, 0), Rate(0, 0, 0), unsupported="opaque")]
        text = render_report(Report(context(harnesses), {"claude": (rows, [])}))
        self.assertFalse(marker(text)["full"])
        self.assertIn("partial selection", text)

    def test_confirmation_is_explained_beside_the_rates(self):
        harnesses = {"claude": HarnessContext([ROUTING], {}, {})}
        rows = [Row(ROUTING.id, Rate(13, 13, 0), Rate(2, 13, 0), initial="REGRESSION")]
        text = render_report(Report(context(harnesses), {"claude": (rows, [])}))
        self.assertIn("1 flagged case re-run 10 more times per side", text)
        self.assertIn("- REGRESSION `routing/why`: base 13/13; head 2/13 (p=", text)
        self.assertIn("confirmed by 10 more runs per side", text)

    def test_mixed_models_raise_a_setup_error(self):
        harnesses = {"claude": HarnessContext([ROUTING], {}, {})}
        runs = outcomes(ROUTING, True, model="a") + outcomes(ROUTING, True, model="b")
        with self.assertRaises(SetupError):
            render_report(Report(context(harnesses), {"claude": (rows_of([ROUTING], runs), runs)}))


class FindingsTest(unittest.TestCase):
    def test_versioned_findings_carry_context_metadata(self):
        found = findings_of(report())
        self.assertEqual((found["version"], found["base"], found["head"], found["runs"], found["full"]),
                         (2, {"ref": "main", "sha": "0" * 40}, {"sha": "1" * 40, "dirty": True},
                          2, True))
        self.assertEqual(found["comparisons"], {"behavior/claude-only": "NOT COMPARABLE",
                                                "behavior/probe": "CLAUDE GAP",
                                                "routing/gap": "NOT COMPARABLE",
                                                "routing/why": "CLAUDE GAP"})
        cases = {c["id"]: c for c in found["harnesses"]["codex"]["cases"]}
        self.assertEqual(cases["routing/why"]["timeout"], 180)
        self.assertEqual(cases["behavior/probe"]["fixture"], "evals/fixtures/probe")
        self.assertEqual(cases["behavior/probe"]["timeout"], 90)
        self.assertEqual(cases["behavior/probe"]["allowed_tools"], ["Read"])

    def test_claude_triage_lists_only_cases_needing_attention(self):
        found = findings_of(report(claude_passes=False))
        self.assertEqual([c["id"] for c in found["cases"]], ["routing/why", "behavior/probe"])
        self.assertNotIn("timeout", found["cases"][0])
        self.assertEqual(findings_of(report(claude_passes=True))["cases"], [])

    def test_single_harness_findings_have_no_comparisons(self):
        data = report()
        del data.results["claude"]
        found = findings_of(data)
        self.assertNotIn("comparisons", found)
        self.assertNotIn("cases", found)

    def test_secrets_are_redacted_from_every_string(self):
        found = json.dumps(findings_of(report()))
        self.assertNotIn(SECRET, found)
        self.assertIn("detail <REDACTED>", found)
        self.assertIn("echo <REDACTED>", found)
        self.assertIn("answer <REDACTED>", found)


class ComparisonTest(unittest.TestCase):
    def test_one_harness_has_nothing_to_compare(self):
        self.assertEqual(comparisons({"claude": ([], [])}, {}), {})


if __name__ == "__main__":
    unittest.main()
