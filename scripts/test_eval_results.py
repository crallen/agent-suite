#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Offline tests for the shared run results every eval module uses.

    scripts/test_eval_results.py        run every test
"""

from __future__ import annotations

import sys
import unittest

sys.dont_write_bytecode = True

import eval_harness as h
import eval_results
from eval_test_support import loaded_suite_modules


class ImportDirectionTest(unittest.TestCase):
    def test_results_depends_only_on_the_harness_contract(self):
        self.assertEqual(loaded_suite_modules("eval_results"), ["eval_harness", "eval_results"])


class ResultsTest(unittest.TestCase):
    def test_redact_replaces_every_nonempty_secret(self):
        text = "token tok-example and key key-example, tok-example again"
        self.assertEqual(eval_results.redact(text, ["tok-example", "", "key-example"]),
                         "token <REDACTED> and key <REDACTED>, <REDACTED> again")

    def test_call_subject_is_a_bash_command_or_sorted_input_json(self):
        bash = h.ToolCall("Bash", {"command": "ls", "description": "list"}, None)
        edit = h.ToolCall("Edit", {"old_string": "a", "file_path": "x.py"}, None)
        self.assertEqual(eval_results._call_subject(bash), "ls")
        self.assertEqual(eval_results._call_subject(edit),
                         '{"file_path": "x.py", "old_string": "a"}')

    def test_routing_evidence_keeps_main_thread_calls_and_drops_native_items(self):
        result = h.RunResult(
            (h.ToolCall("Read", {"file_path": "a.md"}, None),
             h.ToolCall("Bash", {"command": "ls"}, "toolu_parent"),
             h.ToolCall("command_execution", {"command": "pwd"}, None)),
            ("why",), "reply", "result", 0, "none", (), "")
        self.assertEqual(eval_results.RunEvidence.of(result, subagents=False).calls,
                         ('Read: {"file_path": "a.md"}',))
        self.assertEqual(eval_results.RunEvidence.of(result, subagents=True).calls,
                         ('Read: {"file_path": "a.md"}', "[sub] Bash: ls"))


if __name__ == "__main__":
    unittest.main()
