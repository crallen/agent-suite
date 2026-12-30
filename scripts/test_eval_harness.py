#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Offline tests for the shared eval execution contract."""

import sys
import unittest

sys.dont_write_bytecode = True

import eval_harness as h


class EvidenceTests(unittest.TestCase):
    def test_missing_action_visibility_is_uncounted_with_a_reason(self):
        capabilities = h.Capabilities(actions=frozenset({"shell"}))
        capabilities.require("shell")
        with self.assertRaises(h.UnsupportedAssertion) as caught:
            capabilities.require("shell", "file_edit")
        verdict = caught.exception.verdict()
        self.assertFalse(verdict.passed)
        self.assertFalse(verdict.counted)
        self.assertTrue(verdict.unsupported)
        self.assertIn("file_edit", verdict.detail)

    def test_observing_skill_loads_does_not_prove_negative_routing(self):
        partial = h.Capabilities(actions=frozenset({"skill_load"}))
        with self.assertRaises(h.UnsupportedAssertion):
            partial.require_negative_routing()
        h.Capabilities(complete_routing=True).require_negative_routing()

    def test_atomic_edits_cannot_establish_strict_order(self):
        first = h.Action("file_edit", "test_cache.py", 1, "patch")
        same_patch = h.Action("file_edit", "cache.py", 1, "patch")
        later = h.Action("file_edit", "cache.py", 2, "patch")
        with self.assertRaises(h.UnsupportedAssertion):
            first.precedes(same_patch)
        self.assertTrue(first.precedes(later))
        self.assertFalse(later.precedes(first))

    def test_execution_failures_take_precedence_over_missing_evidence(self):
        error = h.RunResult((), (), "interrupted", "eof", 1, "error", (), "")
        timeout = h.RunResult((), (), "", "eof", -15, "timeout", (), "")
        completed = h.RunResult((), (), "", "result", 0, "none", (), "")
        self.assertEqual(error.execution_verdict(), h.Verdict(False, False, "error: 'interrupted'"))
        self.assertEqual(timeout.execution_verdict(), h.Verdict(False, True, "timeout"))
        self.assertIsNone(completed.execution_verdict())

    def test_execution_environment_is_omitted_from_diagnostics(self):
        auth = {"TOKEN": "fixture-value"}
        options = h.Options(auth=auth)
        invocation = h.Invocation(("cli",), env=auth)
        self.assertNotIn("fixture-value", repr(options))
        self.assertNotIn("fixture-value", repr(invocation))


if __name__ == "__main__":
    unittest.main()
