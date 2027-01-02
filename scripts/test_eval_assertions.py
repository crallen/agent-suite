#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Offline tests for assertion shapes, matchers, shell assertions and verdicts.

    scripts/test_eval_assertions.py        run every test

Shell assertions run in the Bubblewrap sandbox; no model CLI runs.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.dont_write_bytecode = True

import eval_assertions
import eval_execution
import eval_harness as h
from eval_claude import read_stream
from eval_codex import CodexHarness
from test_eval_results import loaded_suite_modules

ROOT = Path(__file__).resolve().parent.parent
RECORDINGS = ROOT / "evals" / "recordings"


def read_recording(name: str, route_window: int | None = 3):
    with (RECORDINGS / f"{name}.jsonl").open() as lines:
        return read_stream(lines, route_window)


def call(name: str, parent: str | None = None, **tool_input) -> h.ToolCall:
    return h.ToolCall(name, tool_input, parent)


def run_result(*calls, final_text: str = "", error_class: str = "none") -> h.RunResult:
    return h.RunResult(
        capabilities=h.Capabilities(actions=frozenset({"final_response"}),
                                    complete_routing=True, native_tools=True),
        tool_calls=tuple(calls), routes=(), final_text=final_text, stop="result",
        exit_status=0, error_class=error_class, plugins=(), model="claude-sonnet-5-5",
    )


class ImportDirectionTest(unittest.TestCase):
    def test_assertions_never_import_an_adapter_the_runner_scoring_or_reporting(self):
        self.assertEqual(loaded_suite_modules("eval_assertions"),
                         ["eval_assertions", "eval_execution", "eval_harness",
                          "eval_results", "eval_sandbox", "prose_score"])


class AssertionShapeTest(unittest.TestCase):
    def test_well_formed_assertions_have_no_problem(self):
        for assertion in ({"action_called": "shell:-m unittest"},
                          {"action_not_called": ["file_edit", "shell:git"]},
                          {"order": {"first": "Bash:unittest", "before": "Edit"}},
                          {"order": {"first": "file_edit:^test_", "before": "file_edit"}},
                          {"tool_not_called": ["Write"]},
                          {"final_text": {"match": ["ok"]}},
                          {"shell": {"run": "git log", "not_match": ["x"]}},
                          {"no_paths": ["docs/*"]},
                          {"prose": {"source": {"shell": "cat x"}, "limits": {"bold": 1}}}):
            with self.subTest(assertion=assertion):
                self.assertIsNone(eval_assertions.assertion_problem(assertion))

    def test_malformed_assertions_name_their_problem(self):
        for assertion, problem in [
            ({"a": 1, "b": 2}, "one-key mapping"),
            ({"nope": []}, "unknown assertion type"),
            ({"action_called": "teleport"}, "unknown action"),
            ({"action_called": "shell:"}, "empty regex"),
            ({"action_not_called": []}, "non-empty list"),
            ({"order": {"first": "Bash"}}, "first and before"),
            ({"order": {"first": "bash", "before": "Edit"}}, "invalid native tool matcher"),
            ({"final_text": {"match": ["("]}}, "bad regex"),
            ({"shell": {"run": "ls"}}, "shell takes run"),
            ({"prose": {"source": "final_text", "limits": {"bold": True}}}, "a number"),
        ]:
            with self.subTest(assertion=assertion):
                self.assertIn(problem, eval_assertions.assertion_problem(assertion))


    def test_bad_matchers_fail_before_execution(self):
        for assertion in ({"action_called": "shells"}, {"action_called": "shell:["},
                          {"action_called": []}, {"action_not_called": []},
                          {"action_not_called": ["file_read:"]},
                          {"order": {"first": "shell", "before": "Edit"}},
                          {"order": {"first": "shells", "before": "file_change"}},
                          {"order": {"first": "shell", "before": "file_edit", "typo": 1}}):
            with self.subTest(assertion=assertion):
                self.assertIsNotNone(eval_assertions.assertion_problem(assertion))


class PortableAssertionTest(unittest.TestCase):
    def judge(self, assertion, *actions, kinds=("file_edit", "shell"), error="none"):
        case = h.BehaviorCase("behavior/c", "go", (), 60, False, (assertion,), None)
        result = h.RunResult((), (), "", "result", 0, error, (), "", actions,
                             h.Capabilities(actions=frozenset(kinds)))
        return eval_assertions.judge(case, result, Path("/nonexistent"), {})

    def test_actions_match_subjects_and_missing_evidence_is_uncounted(self):
        command = h.Action("shell", "python -m unittest", 1, "exec", {"other": "edit"})
        self.assertTrue(self.judge({"action_called": "shell:-m unittest"}, command).passed)
        self.assertFalse(self.judge({"action_called": "shell:edit"}, command).passed)
        self.assertTrue(self.judge({"action_not_called": ["file_edit", "shell:git"]}, command).passed)
        self.assertFalse(self.judge({"action_not_called": ["shell"]}, command).passed)
        for assertion in ({"action_not_called": ["agent_start"]}, {"action_called": "agent_start"},
                          {"tool_not_called": ["Write"]}, {"order": {"first": "Read", "before": "Edit"}},
                          {"order": {"first": "shell", "before": "agent_start"}}):
            with self.subTest(assertion=assertion):
                verdict = self.judge(assertion, command)
                self.assertTrue(verdict.unsupported)
                self.assertFalse(verdict.counted)
                self.assertFalse(self.judge(assertion, error="error").unsupported)
                self.assertTrue(self.judge(assertion, error="timeout").counted)

    def codex_verdict(self, assertion, *steps):
        case = h.BehaviorCase("behavior/c", "go", (), 60, False, (assertion,), None)
        parser = CodexHarness().parser(case)
        for i, step in enumerate(steps):
            if step.endswith(".py"):
                item = {"type": "file_change", "changes": [{"path": step, "kind": "update"}]}
            else:
                item = {"type": "command_execution", "command": step, "exit_code": 0}
            item.update(id=str(i), status="completed")
            for phase in ("started", "completed"):
                parser.feed(json.dumps({"type": f"item.{phase}", "item": item}))
        parser.feed('{"type":"turn.completed"}')
        return eval_assertions.judge(case, parser.finish(0, False), ROOT, {})

    def test_codex_positive_read_survives_opaque_commands_but_absence_is_unknown(self):
        steps = ("git status", "cat skills/why/SKILL.md", "git diff")
        self.assertTrue(self.codex_verdict({"action_called": "skill_load:why"}, *steps).passed)
        forbidden = self.codex_verdict({"action_not_called": ["skill_load:why"]}, *steps)
        self.assertTrue(forbidden.counted)
        self.assertFalse(forbidden.passed)
        self.assertTrue(self.codex_verdict({"action_not_called": ["file_edit"]}, *steps).unsupported)

    def test_codex_order_depends_only_on_visibility_through_first_edit(self):
        order = {"order": {"first": "file_edit:^test_", "before": "file_edit:^cache"}}
        edits = ("test_cache.py", "cache.py")
        self.assertTrue(self.codex_verdict(order, *edits, "git diff").passed)
        self.assertTrue(self.codex_verdict(order, edits[0], "git diff").passed)
        self.assertTrue(self.codex_verdict(order, "git diff", *edits).unsupported)
        reversed_order = self.codex_verdict(order, *reversed(edits), "git diff")
        self.assertTrue(reversed_order.counted)
        self.assertFalse(reversed_order.passed)

    def test_final_text_checks_require_response_visibility(self):
        for assertion in ({"final_text": {"not_match": ["warning"]}},
                          {"prose": {"source": "final_text"}}):
            self.assertTrue(self.judge(assertion).unsupported)
            self.assertTrue(self.judge(assertion, kinds=("final_response",)).passed)

    def test_negative_routing_requires_a_complete_window(self):
        case = h.RoutingCase("routing/none", "go", frozenset())
        result = h.RunResult((), (), "", "result", 0, "none", (), "")
        self.assertTrue(eval_assertions.judge(case, result, Path("/nonexistent"), {}).unsupported)

    def test_order_requires_first_allows_missing_second_and_rejects_atomic_order(self):
        order = {"order": {"first": "file_edit:^test_", "before": "file_edit:^cache"}}
        test = h.Action("file_edit", "test_cache.py", 1, "patch")
        code = h.Action("file_edit", "cache.py", 2, "patch")
        self.assertTrue(self.judge(order, test, code).passed)
        self.assertTrue(self.judge(order, test).passed)
        self.assertFalse(self.judge(order, code).passed)
        self.assertFalse(self.judge(order, h.Action("file_edit", "cache.py", 0, "patch"), test).passed)
        verdict = self.judge(order, test, h.Action("file_edit", "cache.py", 1, "patch"))
        self.assertTrue(verdict.unsupported)
        self.assertFalse(verdict.counted)


class AssertionTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.scratch = Path(tmp.name)

    def check(self, assertion: dict, result) -> str | None:
        return eval_assertions.check_assertion(assertion, result, self.scratch, dict(os.environ))

    # order

    def test_order_passes_when_first_precedes_before(self):
        result = run_result(call("Bash", command="python3 -m unittest -v"),
                            call("Edit", file_path="a.py"))
        self.assertIsNone(self.check({"order": {"first": "Bash:unittest", "before": "Edit"}},
                                     result))

    def test_order_fails_when_before_comes_first(self):
        result = run_result(call("Edit", file_path="a.py"),
                            call("Bash", command="python3 -m unittest"))
        self.assertIsNotNone(self.check({"order": {"first": "Bash:unittest", "before": "Edit"}},
                                        result))

    def test_order_fails_when_first_never_occurs(self):
        result = run_result(call("Bash", command="ls"), call("Read", file_path="a.py"))
        self.assertIsNotNone(self.check({"order": {"first": "Bash:unittest", "before": "Edit"}},
                                        result))

    def test_order_passes_when_before_never_occurs(self):
        result = run_result(call("Bash", command="python3 -m unittest"))
        self.assertIsNone(self.check({"order": {"first": "Bash:unittest", "before": "Write"}},
                                     result))

    def test_order_counts_subagent_calls_in_stream_order(self):
        result = run_result(
            call("Agent", subagent_type="debugger"),
            call("Bash", "toolu_agent", command="python3 -m unittest"),
            call("Edit", "toolu_agent", file_path="a.py"),
        )
        self.assertIsNone(self.check({"order": {"first": "Bash:unittest", "before": "Edit"}},
                                     result))

    def test_order_treats_agent_and_task_as_one_native_tool(self):
        result = run_result(call("Agent", subagent_type="debugger"), call("Edit", file_path="a.py"))
        for tool in ("Agent", "Task"):
            with self.subTest(tool=tool):
                self.assertIsNone(self.check({"order": {"first": tool, "before": "Edit"}}, result))

    def test_order_regex_has_no_default_flags(self):
        result = run_result(call("Bash", command="python3 -m unittest"))
        self.assertIsNotNone(self.check({"order": {"first": "Bash:UNITTEST", "before": "Edit"}},
                                        result))
        self.assertIsNone(self.check({"order": {"first": "Bash:(?i)UNITTEST", "before": "Edit"}},
                                     result))

    def test_order_without_a_regex_matches_the_tool_name(self):
        result = run_result(call("Read", file_path="a.py"), call("Edit", file_path="a.py"))
        self.assertIsNone(self.check({"order": {"first": "Read", "before": "Edit"}}, result))

    def test_order_before_with_a_regex_ignores_calls_it_does_not_match(self):
        # A bare `before: Edit` would fail on the notes.md edit; the path narrows it.
        result = run_result(call("Edit", file_path="/repo/notes.md"),
                            call("Edit", file_path="/repo/test_cache.py"),
                            call("Edit", file_path="/repo/cache.py"))
        self.assertIsNone(self.check(
            {"order": {"first": "Edit:test_cache", "before": r"Edit:/cache\.py"}}, result))

    def test_order_before_with_a_regex_fails_when_its_match_comes_first(self):
        result = run_result(call("Edit", file_path="/repo/cache.py"),
                            call("Edit", file_path="/repo/test_cache.py"))
        failure = self.check(
            {"order": {"first": "Edit:test_cache", "before": r"Edit:/cache\.py"}}, result)
        self.assertIn(r"Edit:/cache\.py (call 1) came before Edit:test_cache (call 2)", failure)

    # tool_not_called

    def test_tool_not_called_passes_when_absent(self):
        result = run_result(call("Read", file_path="a.py"))
        self.assertIsNone(self.check({"tool_not_called": ["Write", "Edit"]}, result))

    def test_tool_not_called_fails_on_a_forked_call(self):
        result = run_result(call("Write", "forked-command-spec", file_path="docs/x.md"))
        self.assertIsNotNone(self.check({"tool_not_called": ["Write", "Edit"]}, result))

    # final_text

    def test_final_text_passes_when_every_match_hits_and_no_not_match_does(self):
        result = run_result(final_text="Found it in db.py:25.\nA) one\nB) two")
        self.assertIsNone(self.check(
            {"final_text": {"match": [r"db\.py:25", "(?m)^B\\)"], "not_match": ["LGTM"]}},
            result))

    def test_final_text_fails_on_a_missing_match(self):
        result = run_result(final_text="LGTM")
        self.assertIsNotNone(self.check({"final_text": {"match": [r"db\.py"]}}, result))

    def test_final_text_fails_on_a_not_match_hit(self):
        result = run_result(final_text="## Task Checklist\n- [ ] 1.")
        self.assertIsNotNone(self.check({"final_text": {"not_match": ["## Task Checklist"]}},
                                        result))

    def test_final_text_line_anchors_need_an_inline_flag(self):
        result = run_result(final_text="intro\nA) one")
        self.assertIsNotNone(self.check({"final_text": {"match": [r"^A\)"]}}, result))

    # shell

    def test_assertion_python_cannot_access_host_or_inherited_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            canary = Path(tmp) / "outside"
            canary.touch()
            (self.scratch / "probe.py").write_text(f"""
from pathlib import Path
import os
print(Path("{canary}").exists(), "UNRELATED_TOKEN" in os.environ)
""")
            result = eval_assertions._run_shell("python3 probe.py", self.scratch,
                                          {"UNRELATED_TOKEN": "placeholder"})
            self.assertEqual(result, ("False False\n", None))

    def test_shell_matches_the_commands_stdout_in_scratch(self):
        (self.scratch / "marker.txt").write_text("fix(greet): add --shout\n")
        self.assertIsNone(self.check(
            {"shell": {"run": "cat marker.txt", "match": [r"^fix\(greet\): "],
                       "not_match": ["Co-Authored-By"]}}, run_result()))

    def test_shell_fails_on_a_not_match_hit(self):
        self.assertIsNotNone(self.check(
            {"shell": {"run": "echo 'Co-Authored-By: someone'", "not_match": ["Co-Authored-By"]}},
            run_result()))

    def test_shell_fails_on_a_missing_match(self):
        self.assertIsNotNone(self.check({"shell": {"run": "echo 1", "match": ["^2$"]}},
                                        run_result()))

    def test_shell_fails_when_the_command_exits_nonzero(self):
        # `git log` in a repo without commits prints nothing, which a
        # not_match alone would accept.
        failure = self.check({"shell": {"run": "echo partial; exit 3",
                                        "not_match": ["Co-Authored-By"]}}, run_result())
        self.assertIsNotNone(failure)
        self.assertIn("3", failure)

    # prose

    def test_prose_passes_plain_final_text(self):
        result = read_recording("plain-answer")
        self.assertIsNone(self.check({"prose": {"source": "final_text"}}, result))

    def test_prose_failure_names_the_metric_and_quotes_its_spans(self):
        # The recorded answer bolds three inline labels; its whole stream is
        # read, since the route window closes before the final text.
        result = read_recording("subagent", route_window=None)
        self.assertEqual(self.check({"prose": {"source": "final_text"}}, result),
                         'prose: bold 3 > 0: "Root cause:"; "Verification:"; "Other places:"')

    def test_prose_names_every_failing_metric(self):
        result = run_result(final_text="## Plan\n\nThis is a **robust** and **seamless** fix.")
        failure = self.check({"prose": {"source": "final_text"}}, result)
        self.assertRegex(failure, r'^prose: bold 2 > 0: "robust"; "seamless" \| headers 1 > 0: ')
        self.assertIn("ai_vocab 2 > 1", failure)

    def test_prose_limits_override_the_defaults_for_the_case(self):
        result = read_recording("subagent", route_window=None)
        self.assertIsNone(self.check({"prose": {"source": "final_text", "limits": {"bold": 3}}},
                                     result))

    def test_prose_scores_a_shell_commands_stdout_in_scratch(self):
        (self.scratch / "body.txt").write_text("A **bold** claim.\n")
        self.assertEqual(self.check({"prose": {"source": {"shell": "cat body.txt"}}}, run_result()),
                         'prose: bold 1 > 0: "bold"')

    def test_prose_fails_when_the_shell_source_exits_nonzero(self):
        # An empty stdout would otherwise score as clean prose.
        failure = self.check({"prose": {"source": {"shell": "exit 3"}}}, run_result())
        self.assertRegex(failure, "^prose: shell `exit 3` exited 3")

    # no_paths

    def test_no_paths_passes_when_nothing_matches(self):
        (self.scratch / "docs").mkdir()
        self.assertIsNone(self.check({"no_paths": ["docs/specs/*"]}, run_result()))

    def test_no_paths_fails_when_a_file_matches(self):
        (self.scratch / "docs" / "specs").mkdir(parents=True)
        (self.scratch / "docs" / "specs" / "2026-10-19-backup.md").write_text("# spec\n")
        self.assertIsNotNone(self.check({"no_paths": ["docs/specs/*"]}, run_result()))


class ShellSandboxTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.scratch = Path(tmp.name)

    def test_shell_assertions_cannot_write_the_fixture(self):
        stdout, failure = eval_assertions._run_shell("touch written", self.scratch, {})
        self.assertIsNotNone(failure)
        self.assertFalse((self.scratch / "written").exists())

    def test_a_shell_assertion_past_its_timeout_fails(self):
        with patch.object(eval_assertions, "SHELL_ASSERT_TIMEOUT", 0.5):
            self.assertEqual(eval_assertions._run_shell("sleep 10", self.scratch, {}),
                             ("", "shell `sleep 10` timed out"))
        self.assertFalse(eval_execution._live)

    def test_a_shell_assertion_can_be_interrupted_with_its_children(self):
        with tempfile.TemporaryDirectory() as tmp:
            results = []
            worker = threading.Thread(target=lambda: results.append(
                eval_assertions._run_shell("sleep 3", Path(tmp), {"PATH": os.defpath})))
            worker.start()
            deadline = time.monotonic() + 2
            while not eval_execution._live and time.monotonic() < deadline:
                time.sleep(0.01)
            eval_execution.kill_live_runs()
            worker.join(1)
            self.assertFalse(worker.is_alive())
            self.assertIsNotNone(results[0][1])
            self.assertFalse(eval_execution._live)


if __name__ == "__main__":
    unittest.main()
