#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml"]
# ///
"""Offline tests for preflight plans, individual runs and confirmation scheduling.

    scripts/test_eval_runner.py        run every test

No model CLI runs: each run's harness process is faked where the runner looks it up.
"""

from __future__ import annotations

import contextlib
import io
import os
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.dont_write_bytecode = True

import eval_execution
import eval_harness as h
import eval_results
import eval_runner
import eval_scoring
from eval_claude import ROUTE_WINDOW, ClaudeHarness
from eval_codex import CodexHarness
from test_eval_results import loaded_suite_modules

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent


def call(name: str, parent: str | None = None, **tool_input) -> h.ToolCall:
    return h.ToolCall(name, tool_input, parent)


def run_result(*calls, final_text: str = "", error_class: str = "none",
               routes: tuple[str, ...] = ()) -> h.RunResult:
    return h.RunResult(
        capabilities=h.Capabilities(actions=frozenset({"final_response"}),
                                    complete_routing=True, native_tools=True),
        tool_calls=tuple(calls), routes=routes, final_text=final_text, stop="result",
        exit_status=0, error_class=error_class, plugins=(), model="claude-sonnet-5-5",
    )


def git_out(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                          text=True, check=True).stdout


def claude_plan(cases):
    return eval_runner.Plan(ClaudeHarness(), h.Options(), cases, [], {}, {})


class ImportDirectionTest(unittest.TestCase):
    def test_runner_never_imports_the_cli(self):
        self.assertEqual(loaded_suite_modules("eval_runner"), [
            "eval_assertions", "eval_cases", "eval_claude", "eval_codex", "eval_execution",
            "eval_fixtures", "eval_harness", "eval_mutations", "eval_reporting", "eval_results",
            "eval_runner", "eval_sandbox", "eval_scoring", "eval_selection", "prose_score"])

    def test_no_eval_module_imports_the_cli(self):
        for path in sorted(SCRIPTS.glob("eval_*.py")):
            with self.subTest(module=path.stem):
                self.assertNotIn("run_evals", loaded_suite_modules(path.stem))

    def test_runs_fake_the_process_and_fixture_where_run_one_looks_them_up(self):
        # Offline tests patch these on eval_runner; a lookup elsewhere would
        # reach a real harness.
        self.assertIs(eval_runner.run_one.__globals__, vars(eval_runner))
        self.assertLessEqual({"run_process", "prepare_fixture"},
                             set(eval_runner.run_one.__code__.co_names))
        self.assertLessEqual({"eval_sides", "evaluate", "build_report"},
                             set(eval_runner.execute.__code__.co_names))


class RunOneTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("shutil.which", return_value="/bin/claude"))

    def test_a_run_that_raises_is_an_error_outcome_not_an_abort(self):
        # An empty before/ makes the fixture's `git commit` fail before claude
        # starts; the run must come back as an uncounted error naming the cause.
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp) / "fixture"
            (fixture / "before").mkdir(parents=True)
            case = h.BehaviorCase(
                id="behavior/x", prompt="p", allowed_tools=(), timeout=60, stage=False,
                asserts=({"tool_not_called": ["Write"]},), fixture=fixture)
            side = eval_runner.Side("head", ROOT)
            outcome = eval_runner.run_one(case, side, claude_plan([case]), n=1)
        self.assertEqual((outcome.case_id, outcome.side), ("behavior/x", "head"))
        self.assertFalse(outcome.verdict.counted)
        self.assertIn("CalledProcessError", outcome.verdict.detail)
        self.assertEqual(eval_scoring.Rate.of([outcome.verdict]).errors, 1)
        self.assertEqual(outcome.n, 1)
        self.assertIsNone(outcome.evidence)

    def run_routing(self, result) -> object:
        case = h.RoutingCase(id="routing/why", prompt="p", targets=frozenset({"why"}))
        side = eval_runner.Side("base", ROOT)
        with patch.object(eval_runner, "run_process", return_value=result):
            return eval_runner.run_one(case, side, claude_plan([case]), n=4)

    def test_outcome_carries_its_run_number_and_the_runs_evidence(self):
        outcome = self.run_routing(run_result(
            call("Skill", skill="why"),
            call("Bash", command="git log"),
            call("Read", parent="toolu_1", file_path="/sub/agent/read"),
            final_text="done", routes=("why",)))
        self.assertEqual(outcome.n, 4)
        self.assertEqual(outcome.evidence, eval_results.RunEvidence(
            routes=("why",), calls=('Skill: {"skill": "why"}', "Bash: git log"),
            final_text="done"))

    def test_evidence_caps_the_calls_their_subjects_and_the_text(self):
        long_command = "x" * (eval_results.SUBJECT_CHARS + 50)
        calls = [call("Bash", command=f"echo {i}") for i in range(eval_results.EVIDENCE_CALLS)]
        outcome = self.run_routing(run_result(
            call("Bash", command=long_command), *calls,
            final_text="t" * (eval_results.TEXT_CHARS + 1)))
        evidence = outcome.evidence
        self.assertEqual(len(evidence.calls), eval_results.EVIDENCE_CALLS)
        self.assertEqual(evidence.calls[0], "Bash: " + "x" * eval_results.SUBJECT_CHARS)
        self.assertEqual(evidence.calls[-1], f"Bash: echo {eval_results.EVIDENCE_CALLS - 2}")
        self.assertEqual(evidence.final_text, "t" * eval_results.TEXT_CHARS)

    def test_an_error_run_carries_no_evidence(self):
        outcome = self.run_routing(run_result(final_text="API Error", error_class="error"))
        self.assertFalse(outcome.verdict.counted)
        self.assertEqual(outcome.n, 4)
        self.assertIsNone(outcome.evidence)

    def test_behavior_evidence_keeps_subagent_calls_tagged(self):
        # Behavior asserts judge every call, so a forked or delegated run's
        # calls are the evidence triage needs; routing keeps the main thread.
        case = h.BehaviorCase(
            id="behavior/x", prompt="/code-review", allowed_tools=(), timeout=60,
            stage=False, asserts=({"tool_not_called": ["Write"]},), fixture=None)
        side = eval_runner.Side("head", ROOT)
        result = run_result(call("Agent", subagent_type="code-reviewer"),
                            call("Bash", parent="toolu_1", command="git diff"),
                            final_text="review")
        with patch.object(eval_runner, "prepare_fixture"), \
                patch.object(eval_runner, "run_process", return_value=result):
            outcome = eval_runner.run_one(case, side, claude_plan([case]), n=2)
        self.assertEqual(outcome.evidence.calls,
                         ('Agent: {"subagent_type": "code-reviewer"}', "[sub] Bash: git diff"))

    def test_a_timed_out_run_keeps_its_evidence(self):
        outcome = self.run_routing(run_result(final_text="partial", error_class="timeout"))
        self.assertTrue(outcome.verdict.counted)
        self.assertEqual(outcome.evidence.final_text, "partial")

    def routing_scratch(self, fixture: Path | None) -> dict:
        """What a routing run's scratch dir holds when claude starts in it."""
        seen = {}

        def fake_run_claude(invocation, scratch, timeout, parser, secrets):
            seen["window"] = parser.route_window
            seen["files"] = sorted(p.name for p in scratch.iterdir())
            if (scratch / ".git").is_dir():
                seen["status"] = sorted(git_out(scratch, "status", "--porcelain").splitlines())
                seen["commits"] = git_out(scratch, "rev-list", "--count", "HEAD").strip()
            return run_result(routes=("code-reviewer",))

        case = h.RoutingCase(id="routing/code-reviewer", prompt="review my changes",
                                     targets=frozenset({"code-reviewer"}), fixture=fixture)
        side = eval_runner.Side("head", ROOT)
        with patch.object(eval_runner, "run_process", side_effect=fake_run_claude):
            outcome = eval_runner.run_one(case, side, claude_plan([case]), n=1)
        self.assertTrue(outcome.verdict.passed, outcome.verdict.detail)
        return seen

    def test_routing_run_without_a_fixture_starts_in_an_empty_directory(self):
        seen = self.routing_scratch(None)
        self.assertEqual(seen, {"window": ROUTE_WINDOW, "files": []})

    def test_routing_run_with_a_fixture_starts_in_its_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp)
            for path, body in {"before/db.py": "one\n", "after/db.py": "two\n"}.items():
                (fixture / path).parent.mkdir(parents=True, exist_ok=True)
                (fixture / path).write_text(body)
            seen = self.routing_scratch(fixture)
        self.assertEqual(seen, {"window": ROUTE_WINDOW, "files": [".git", "db.py"],
                                "status": [" M db.py"], "commits": "1"})


class ConfirmationTest(unittest.TestCase):
    """The main pass, then 10 more runs per side for each REGRESSION or FIXED
    case. run_one is stubbed: each (case, side) replays a script of passes."""

    SIDES = eval_runner.Sides(
        base=eval_runner.Side("base", ROOT),
        head=eval_runner.Side("head", ROOT),
    )

    def evaluate(self, scripts: dict[str, tuple[str, str]], on_run=None) -> dict:
        """scripts maps a case id to (base, head) strings of p and f, one per run."""
        cases = [h.RoutingCase(id=i, prompt="p", targets=frozenset({"why"}))
                 for i in scripts]
        self.calls: dict[tuple[str, str], int] = {}
        lock = threading.Lock()

        def fake_run_one(case, side, plan, n):
            with lock:
                self.calls[(case.id, side.name)] = self.calls.get((case.id, side.name), 0) + 1
            if on_run:
                on_run(case, side, n)
            script = scripts[case.id][side.name == "head"]
            verdict = h.Verdict(script[n - 1] == "p", True, "stub")
            return eval_results.Outcome(case.id, side.name, verdict, (), "claude-sonnet-5-5", n)

        with patch.object(eval_runner, "run_one", side_effect=fake_run_one), \
                contextlib.redirect_stderr(io.StringIO()) as self.progress:
            rows, self.outcomes = eval_runner.evaluate(
                {"claude": claude_plan(cases)}, self.SIDES, runs=3, jobs=1)["claude"]
        return {r.case_id: r for r in rows}

    def test_only_the_harness_with_a_regression_gets_confirmation_runs(self):
        cases = [h.RoutingCase("routing/why", "p", frozenset({"why"}))]
        plans = {"claude": claude_plan(cases),
                 "codex": eval_runner.Plan(CodexHarness(), h.Options(), cases, [], {}, {})}

        def fake_run_one(case, side, plan, n):
            passed = plan.harness.name == "claude" or side.name == "base"
            return eval_results.Outcome(case.id, side.name, h.Verdict(passed, True, "stub"), (), "", n)

        with patch.object(eval_runner, "run_one", side_effect=fake_run_one), \
                contextlib.redirect_stderr(io.StringIO()):
            results = eval_runner.evaluate(plans, self.SIDES, runs=3, jobs=2)
        self.assertEqual(len(results["claude"][1]), 6)
        self.assertEqual(len(results["codex"][1]), 26)
        self.assertEqual(results["codex"][0][0].status, "REGRESSION")
        self.assertEqual(results["claude"][0][0].status, "PASS")

    def test_each_outcome_carries_its_run_number_confirmation_runs_numbered_on(self):
        self.evaluate({"routing/pass": ("ppp", "ppp"),
                       "routing/fixed": ("fff" + "f" * 10, "ppp" + "p" * 10)})
        numbers = {}
        for o in self.outcomes:
            numbers.setdefault((o.case_id, o.side), []).append(o.n)
        self.assertEqual({k: sorted(v) for k, v in numbers.items()}, {
            ("routing/pass", "base"): [1, 2, 3], ("routing/pass", "head"): [1, 2, 3],
            ("routing/fixed", "base"): list(range(1, 14)),
            ("routing/fixed", "head"): list(range(1, 14)),
        })

    def test_only_flagged_cases_get_ten_more_runs_per_side(self):
        rows = self.evaluate({
            "routing/pass": ("ppp", "ppp"),
            "routing/fail": ("fff", "fpf"),
            "routing/regression": ("ppp" + "p" * 10, "fff" + "f" * 10),
            "routing/fixed": ("fff" + "f" * 10, "ppp" + "p" * 10),
        })
        self.assertEqual(self.calls, {
            ("routing/pass", "base"): 3, ("routing/pass", "head"): 3,
            ("routing/fail", "base"): 3, ("routing/fail", "head"): 3,
            ("routing/regression", "base"): 13, ("routing/regression", "head"): 13,
            ("routing/fixed", "base"): 13, ("routing/fixed", "head"): 13,
        })
        self.assertEqual({i: (str(r.base), str(r.head), r.status, r.initial)
                          for i, r in rows.items()}, {
            "routing/pass": ("3/3", "3/3", "PASS", None),
            "routing/fail": ("0/3", "1/3", "FAIL", None),
            "routing/regression": ("13/13", "0/13", "REGRESSION", "REGRESSION"),
            "routing/fixed": ("0/13", "13/13", "FIXED", "FIXED"),
        })
        self.assertEqual(eval_scoring.exit_code(r.status for r in rows.values()), 1)
        # Confirmation runs are numbered on from the main pass's.
        self.assertIn("head routing/fixed #13:", self.progress.getvalue())
        self.assertNotIn("#14:", self.progress.getvalue())

    def test_a_flagged_case_is_rescored_on_all_its_runs_and_may_flip_back(self):
        # base 3/3 then 5/10 is 8/13, under two thirds; head 1/3 then 3/10 is 4/13.
        row = self.evaluate({"routing/noisy": ("ppp" + "pfpfpfpfpf", "fpf" + "pffpffpfff")})[
            "routing/noisy"]
        self.assertEqual((str(row.base), str(row.head)), ("8/13", "4/13"))
        self.assertEqual((row.status, row.initial, row.rechecked), ("FAIL", "REGRESSION", True))
        self.assertEqual(eval_scoring.exit_code([row.status]), 0)

    def test_a_flagged_case_still_across_the_line_by_a_noisy_gap_is_unstable(self):
        # base 12/13 passes and head 8/13 fails, but p is 0.16.
        row = self.evaluate({"routing/noisy": ("ppp" + "p" * 9 + "f", "fpf" + "pppppppfff")})[
            "routing/noisy"]
        self.assertEqual((str(row.base), str(row.head)), ("12/13", "8/13"))
        self.assertEqual((row.status, row.initial), ("UNSTABLE", "REGRESSION"))
        self.assertEqual(eval_scoring.exit_code([row.status]), 0)

    def test_stop_signal_during_confirmation_unwinds_like_the_main_pass(self):
        saved = {s: signal.getsignal(s) for s in eval_execution.STOP_SIGNALS}
        self.addCleanup(lambda: [signal.signal(s, h) for s, h in saved.items()])
        self.addCleanup(eval_execution._stopping.clear)
        eval_execution.install_stop_handlers()

        def stop_at_the_first_confirmation_run(case, side, n):
            if n == 4 and side.name == "base":
                os.kill(os.getpid(), signal.SIGTERM)
                # Block until the handler has run, however the OS delivers it.
                self.assertTrue(eval_execution._stopping.wait(5))

        with self.assertRaises(KeyboardInterrupt):
            self.evaluate({"routing/regression": ("ppp" + "p" * 10, "fff" + "f" * 10)},
                          on_run=stop_at_the_first_confirmation_run)
        self.assertTrue(eval_execution._stopping.is_set())
        # The queued confirmation runs were canceled while the first slept.
        self.assertEqual(self.calls, {("routing/regression", "base"): 4,
                                      ("routing/regression", "head"): 3})


if __name__ == "__main__":
    unittest.main()
