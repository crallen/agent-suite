#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Offline tests for pass rates, statuses, confirmation and the exit policy.

    scripts/test_eval_scoring.py        run every test
"""

from __future__ import annotations

import sys
import unittest

sys.dont_write_bytecode = True

import eval_harness as h
from eval_results import Outcome
from eval_scoring import Rate, Row, confirmed_status, exit_code, gap_p_value, rows_of, status
from eval_test_support import loaded_suite_modules


class ImportDirectionTest(unittest.TestCase):
    def test_scoring_never_imports_the_runner(self):
        self.assertEqual(loaded_suite_modules("eval_scoring"),
                         ["eval_harness", "eval_results", "eval_scoring"])


def rate(passes: int, counted: int, errors: int = 0) -> Rate:
    return Rate(passes=passes, counted=counted, errors=errors)


class StatusTest(unittest.TestCase):
    def test_regression_when_base_passes_and_head_fails(self):
        self.assertEqual(status(rate(3, 3), rate(1, 3)), "REGRESSION")

    def test_fixed_when_base_fails_and_head_passes(self):
        self.assertEqual(status(rate(0, 3), rate(2, 3)), "FIXED")

    def test_pass_and_fail_when_both_sides_agree(self):
        self.assertEqual(status(rate(2, 3), rate(3, 3)), "PASS")
        self.assertEqual(status(rate(1, 3), rate(0, 3)), "FAIL")

    def test_two_thirds_is_the_pass_line(self):
        self.assertEqual(status(rate(4, 5), rate(3, 5)), "REGRESSION")
        self.assertEqual(status(rate(2, 2, 1), rate(2, 3)), "PASS")

    def test_fewer_than_two_counted_runs_is_inconclusive_never_regression(self):
        self.assertEqual(status(rate(3, 3), rate(0, 1, 2)), "INCONCLUSIVE")
        self.assertEqual(status(rate(0, 0, 3), rate(3, 3)), "INCONCLUSIVE")

    def test_rate_excludes_errors_and_counts_timeouts_as_failures(self):
        verdicts = [h.Verdict(True, True, ""), h.Verdict(False, True, "timeout"),
                    h.Verdict(False, False, "error")]
        self.assertEqual(Rate.of(verdicts), rate(1, 2, 1))

    def test_gap_p_value_is_fishers_exact_test_two_sided(self):
        # Published worked examples: the tea tasting (3/4 vs 1/4) and the
        # dieting table (1/12 vs 9/12).
        self.assertAlmostEqual(gap_p_value(rate(3, 4), rate(1, 4)), 34 / 70)
        self.assertAlmostEqual(gap_p_value(rate(1, 12), rate(9, 12)), 0.002759, places=6)
        self.assertEqual(gap_p_value(rate(5, 5), rate(5, 5)), 1.0)
        self.assertEqual(gap_p_value(rate(0, 5), rate(0, 5)), 1.0)

    def test_confirmed_gap_must_be_wider_than_noise(self):
        # Splits identical configs produced in practice are UNSTABLE either way round.
        for low, high in ((rate(9, 15), rate(14, 15)),
                          (rate(6, 10), rate(9, 10)),
                          (rate(3, 8), rate(8, 8))):
            self.assertEqual(confirmed_status(low, high), "UNSTABLE")
            self.assertEqual(confirmed_status(high, low), "UNSTABLE")
        self.assertEqual(confirmed_status(rate(13, 13), rate(6, 13)), "REGRESSION")
        self.assertEqual(confirmed_status(rate(6, 13), rate(13, 13)), "FIXED")

    def test_a_confirmed_case_on_one_side_of_the_line_keeps_its_plain_status(self):
        self.assertEqual(confirmed_status(rate(13, 13), rate(9, 13)), "PASS")
        self.assertEqual(confirmed_status(rate(8, 13), rate(0, 13)), "FAIL")
        self.assertEqual(confirmed_status(rate(13, 13), rate(0, 1, 12)), "INCONCLUSIVE")

    def test_exit_code_is_one_only_with_a_regression(self):
        self.assertEqual(exit_code(["PASS", "FIXED", "UNSTABLE", "INCONCLUSIVE", "FAIL"]), 0)
        self.assertEqual(exit_code(["PASS", "REGRESSION"]), 1)


class RowTest(unittest.TestCase):
    CASE = h.RoutingCase(id="routing/why", prompt="why is this here", targets=frozenset({"why"}))

    def outcome(self, side: str, n: int, verdict: h.Verdict) -> Outcome:
        return Outcome(self.CASE.id, side, verdict, (), "claude-sonnet-5-5", n)

    def test_runtime_evidence_loss_overrides_rates_and_regressions(self):
        outcomes = [self.outcome(side, n, h.Verdict(side == "base", True, "ok"))
                    for side in ("base", "head") for n in (1, 2)]
        outcomes.append(self.outcome("head", 3,
                                     h.UnsupportedAssertion("cannot observe").verdict()))
        [row] = rows_of([self.CASE], outcomes)
        self.assertEqual(row.status, "UNSUPPORTED")
        self.assertEqual(row.unsupported, "cannot observe")
        self.assertEqual(row.head.errors, 0)
        self.assertEqual(exit_code(["REGRESSION", row.status]), 2)

    def test_rows_rate_each_side_separately_in_case_order(self):
        other = h.RoutingCase(id="routing/none", prompt="hi", targets=frozenset())
        outcomes = [self.outcome("base", 1, h.Verdict(True, True, "ok")),
                    self.outcome("head", 1, h.Verdict(False, True, "miss")),
                    self.outcome("head", 2, h.Verdict(False, False, "rate limit"))]
        rows = rows_of([other, self.CASE], outcomes)
        self.assertEqual(rows, [Row("routing/none", rate(0, 0), rate(0, 0)),
                                Row("routing/why", rate(1, 1), rate(0, 1, 1))])

    def test_a_rechecked_row_is_scored_by_confirmation(self):
        noisy = Row("routing/why", rate(12, 13), rate(8, 13), initial="REGRESSION")
        self.assertTrue(noisy.rechecked)
        self.assertEqual(noisy.status, "UNSTABLE")
        self.assertEqual(Row("routing/why", rate(12, 13), rate(8, 13)).status, "REGRESSION")


if __name__ == "__main__":
    unittest.main()
