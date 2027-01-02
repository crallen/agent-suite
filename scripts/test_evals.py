#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml"]
# ///
"""Tests for the eval runner. No model calls: the stream parser reads recordings.

    scripts/test_evals.py           run every test
    scripts/test_evals.py -v        name each test as it runs

The scripts under test have hyphenated names, so they load through importlib.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import warnings
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
RECORDINGS = ROOT / "evals" / "recordings"


def load_script(filename: str):
    sys.dont_write_bytecode = True  # no scripts/__pycache__ left behind
    name = filename.removesuffix(".py").replace("-", "_")
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve annotations through here
    spec.loader.exec_module(module)
    return module


run_evals = load_script("run-evals.py")

import eval_harness as h
import eval_results


def read_recording(name: str, route_window: int | None = 3):
    with (RECORDINGS / f"{name}.jsonl").open() as lines:
        return run_evals.read_stream(lines, route_window)


class CodexRecordingTest(unittest.TestCase):
    def events(self, name):
        with (RECORDINGS / "codex" / f"{name}.jsonl").open() as lines:
            return [json.loads(line) for line in lines]

    def test_routing_capture_contains_direct_and_batched_skill_reads(self):
        events = self.events("routing")
        commands = [e["item"] for e in events if e["type"] == "item.completed"
                    and e["item"]["type"] == "command_execution"]
        self.assertIn("skills/alpha/SKILL.md", commands[0]["command"])
        self.assertIn("skills/alpha/SKILL.md skills/beta/SKILL.md", commands[1]["command"])
        self.assertEqual([c["exit_code"] for c in commands], [0, 0])
        self.assertIn("blue", commands[1]["aggregated_output"])
        self.assertIn("amber", commands[0]["aggregated_output"])
        self.assertEqual(events[-1]["type"], "turn.completed")

    def test_edit_capture_has_a_completed_patch_and_final_answer(self):
        events = self.events("edit")
        items = [e["item"] for e in events if e["type"] == "item.completed"]
        patch, = [item for item in items if item["type"] == "file_change"]
        self.assertEqual(patch["status"], "completed")
        self.assertEqual({change["path"]: change["kind"] for change in patch["changes"]},
                         {"$FIXTURE/note.txt": "update", "$FIXTURE/copy.txt": "add"})
        self.assertEqual(items[-1]["phase"], "final_answer")
        self.assertEqual(events[-1]["type"], "turn.completed")

    def test_failed_turn_capture_has_no_successful_completion(self):
        events = self.events("error")
        self.assertEqual(events[-1]["type"], "turn.failed")
        self.assertTrue(events[-1]["error"]["message"])
        self.assertNotIn("turn.completed", [e["type"] for e in events])

    def test_reference_read_and_failed_shell_command_still_complete_the_turn(self):
        events = self.events("no-route")
        commands = [e["item"] for e in events if e["type"] == "item.completed"
                    and e["item"]["type"] == "command_execution"]
        self.assertTrue(any("reference/color.md" in c["command"] and c["exit_code"] == 0
                            for c in commands))
        self.assertTrue(any(c["exit_code"] == 1 for c in commands))
        self.assertFalse(any("SKILL.md" in c["command"] for c in commands))
        self.assertEqual(events[-1]["type"], "turn.completed")


class StreamParserTest(unittest.TestCase):
    def test_skill_call_is_a_route_but_reading_continues(self):
        # The recording was cut right after the Skill call, so the stream
        # ends without a result: the parser kept reading instead of stopping.
        result = read_recording("route-skill")
        self.assertEqual(result.routes, ("docker-best-practices",))
        self.assertEqual(result.stop, "eof")
        self.assertEqual([c.name for c in result.tool_calls], ["Skill"])

    def test_skill_loads_are_collected_until_the_window_closes(self):
        lines = [
            assistant_tool_use("Skill", {"skill": "coding-guardrails"}, parent=None),
            assistant_tool_use("Skill", {"skill": "backend-patterns"}, parent=None),
            assistant_tool_use("Read", {"file_path": "app.py"}, parent=None),
            assistant_tool_use("Skill", {"skill": "test-strategy"}, parent=None),
        ]
        result = run_evals.read_stream(lines, route_window=3)
        self.assertEqual(result.routes, ("coding-guardrails", "backend-patterns"))
        self.assertEqual(result.stop, "window")
        self.assertEqual(result.error_class, "none")
        self.assertEqual(len(result.tool_calls), 3)

    def test_skill_load_then_an_answer_reads_to_the_result(self):
        lines = [
            assistant_tool_use("Skill", {"skill": "why"}, parent=None),
            json.dumps({"type": "result", "is_error": False, "result": "Because."}),
        ]
        result = run_evals.read_stream(lines, route_window=3)
        self.assertEqual((result.routes, result.stop), (("why",), "result"))
        self.assertEqual(result.final_text, "Because.")

    def test_agent_call_stops_the_stream_after_earlier_skill_loads(self):
        lines = [
            assistant_tool_use("Read", {"file_path": "skills/why/SKILL.md"}, parent=None),
            tool_result(),
            assistant_tool_use("Agent", {"subagent_type": "debugger"}, parent=None),
            assistant_tool_use("Read", {"file_path": "a.py"}, parent=None),
        ]
        result = run_evals.read_stream(lines, route_window=3)
        self.assertEqual(result.routes, ("why", "debugger"))
        self.assertEqual(result.stop, "route")
        self.assertEqual(len(result.tool_calls), 2)

    def test_init_event_model_is_reported(self):
        self.assertEqual(read_recording("no-route").model, "claude-sonnet-5-5")

    def test_agent_call_routes_to_its_subagent_type(self):
        result = read_recording("route-agent")
        self.assertEqual(result.routes, ("security-analyst",))
        self.assertEqual(result.stop, "route")
        self.assertEqual(result.tool_calls[0].name, "Agent")
        self.assertIsNone(result.tool_calls[0].parent_tool_use_id)

    def test_truncated_skill_read_has_no_confirmed_route(self):
        result = read_recording("route-read")
        self.assertEqual(result.routes, ())
        self.assertEqual(result.stop, "eof")  # cut after the Read; no kill there

    def test_answer_without_tools_has_no_route_and_keeps_the_final_text(self):
        result = read_recording("no-route")
        self.assertEqual(result.routes, ())
        self.assertEqual(result.tool_calls, ())
        self.assertEqual(result.stop, "result")
        self.assertEqual(result.error_class, "none")
        self.assertTrue(result.final_text.startswith("A process is an independent"))

    def test_window_closes_after_three_calls_without_a_route(self):
        result = read_recording("window")
        self.assertEqual(result.routes, ())
        self.assertEqual(result.stop, "window")
        self.assertEqual(result.error_class, "none")
        self.assertEqual(
            [c.input["file_path"] for c in result.tool_calls],
            ["$TMP/a.txt", "$TMP/b.txt", "$TMP/c.txt"],
        )

    def test_window_counts_only_the_calls_it_allows(self):
        result = read_recording("window", route_window=2)
        self.assertEqual(result.stop, "window")
        self.assertEqual(len(result.tool_calls), 2)

    def test_no_window_reads_to_the_end(self):
        result = read_recording("window", route_window=None)
        self.assertEqual(result.stop, "eof")
        self.assertEqual(len(result.tool_calls), 3)

    def test_error_result_classifies_as_error_despite_success_subtype(self):
        result = read_recording("error")
        self.assertEqual(result.error_class, "error")
        self.assertEqual(result.stop, "result")
        self.assertIn("no-such-model-xyz", result.final_text)

    def test_init_event_plugins_are_reported(self):
        result = read_recording("no-route")
        self.assertEqual(
            set(result.plugins),
            {"cc-plugin-agents-md", "cc-plugin-telemetry", "cc-plugin-plugin-authoring"},
        )

    def test_subagent_calls_are_kept_but_do_not_count_toward_the_window(self):
        lines = [
            assistant_tool_use("Agent", {"subagent_type": "debugger"}, parent=None),
            assistant_tool_use("Bash", {"command": "ls"}, parent="toolu_parent"),
            assistant_tool_use("Bash", {"command": "ls"}, parent="toolu_parent"),
            assistant_tool_use("Skill", {"skill": "why"}, parent="toolu_parent"),
            assistant_tool_use("Read", {"file_path": "a.txt"}, parent=None),
        ]
        result = run_evals.read_stream(lines, route_window=None)
        self.assertEqual(len(result.tool_calls), 5)
        self.assertEqual(result.tool_calls[1].parent_tool_use_id, "toolu_parent")
        self.assertEqual(result.routes, ("debugger",))

    def test_background_subagent_run_reads_past_the_first_result(self):
        # /debugger launches the agent in the background: the main thread
        # returns a result at once, then the subagent works, then a second
        # main-thread turn ends with the result that matters.
        result = read_recording("subagent", route_window=None)
        self.assertEqual(result.stop, "result")
        self.assertEqual(result.error_class, "none")
        self.assertTrue(result.final_text.startswith("Fixed. An order of exactly 10"))
        agent_call = result.tool_calls[0]
        self.assertEqual((agent_call.name, agent_call.parent_tool_use_id), ("Agent", None))
        subagent_calls = [c.name for c in result.tool_calls
                          if c.parent_tool_use_id == "toolu_015KM4KLp8pnxHeXAW9JTrXc"]
        self.assertEqual(subagent_calls, ["Bash", "Bash", "Bash", "Edit", "Edit"])
        self.assertEqual(result.tool_calls[-1].parent_tool_use_id, None)

    def test_forked_command_calls_carry_the_fork_as_parent(self):
        result = read_recording("fork", route_window=None)
        self.assertEqual(
            [(c.name, c.parent_tool_use_id) for c in result.tool_calls],
            [("Read", "forked-command-code-review"), ("Glob", "forked-command-code-review")],
        )
        self.assertIn("db.py:25", result.final_text)
        self.assertEqual(result.error_class, "none")

    def test_command_whose_shell_injection_was_denied_is_an_error(self):
        # The CLI never calls the model and reports a clean, empty result.
        result = read_recording("command-denied", route_window=None)
        self.assertEqual(result.tool_calls, ())
        self.assertEqual(result.error_class, "error")

    def test_stderr_marker_in_a_tool_result_is_not_a_failed_command(self):
        # Only the CLI's own main-thread string message marks a denied `!`
        # line; a tool result that merely contains the text (a file being
        # read, a subagent's output) does not.
        def user(content, parent):
            return json.dumps({"type": "user", "parent_tool_use_id": parent,
                               "message": {"role": "user", "content": content}})
        tool_result = [{"type": "tool_result", "tool_use_id": "toolu_x",
                        "content": "<local-command-stderr>quoted</local-command-stderr>"}]
        clean = json.dumps({"type": "result", "is_error": False, "result": "Done."})
        for line in (user(tool_result, None), user(tool_result, "toolu_parent"),
                     user("<local-command-stderr>x</local-command-stderr>", "toolu_parent")):
            with self.subTest(line=line):
                result = run_evals.read_stream([line, clean], route_window=None)
                self.assertEqual(result.error_class, "none")

    def test_task_is_accepted_as_the_agent_tool_name(self):
        lines = [assistant_tool_use("Task", {"subagent_type": "Plan"}, parent=None)]
        self.assertEqual(run_evals.read_stream(lines, 3).routes, ("Plan",))


def tool_result(call_id="toolu_x", *, failed=False):
    block = {"type": "tool_result", "tool_use_id": call_id, "is_error": failed}
    return json.dumps({"type": "user", "message": {"content": [block]}})


def assistant_tool_use(name: str, tool_input: dict, parent: str | None, call_id="toolu_x") -> str:
    return json.dumps({
        "type": "assistant",
        "parent_tool_use_id": parent,
        "message": {"content": [{"type": "tool_use", "id": call_id, "name": name,
                                 "input": tool_input}]},
    })


# Stands in for claude: replays a recording, then sleeps and exits as told.
FAKE_CLAUDE = (
    "import sys, time\n"
    "sys.stdout.write(open(sys.argv[1]).read()); sys.stdout.flush()\n"
    "time.sleep(float(sys.argv[2])); sys.exit(int(sys.argv[3]))\n"
)


class RunClaudeTest(unittest.TestCase):
    def run_fake(self, recording: str | Path, sleep: float, exit_code: int, timeout: float,
                 route_window: int | None = 3):
        stream = recording if isinstance(recording, Path) else RECORDINGS / f"{recording}.jsonl"
        cmd = [sys.executable, "-c", FAKE_CLAUDE, str(stream), str(sleep), str(exit_code)]
        with tempfile.TemporaryDirectory() as scratch:
            return run_evals.run_process(h.Invocation(tuple(cmd), {}), Path(scratch), timeout,
                                         run_evals.ClaudeParser(route_window))

    def test_process_is_killed_at_an_agent_call(self):
        result = self.run_fake("route-agent", sleep=60, exit_code=0, timeout=30)
        self.assertEqual(result.stop, "route")
        self.assertEqual(result.error_class, "none")
        self.assertNotEqual(result.exit_status, 0)

    def test_process_outlives_a_skill_load_until_the_window_closes(self):
        with tempfile.TemporaryDirectory() as tmp:
            stream = Path(tmp) / "stream.jsonl"
            stream.write_text("\n".join([
                assistant_tool_use("Skill", {"skill": "why"}, parent=None),
                assistant_tool_use("Bash", {"command": "git log"}, parent=None),
                assistant_tool_use("Bash", {"command": "git blame"}, parent=None),
            ]) + "\n")
            result = self.run_fake(stream, sleep=60, exit_code=0, timeout=30)
        self.assertEqual((result.routes, result.stop), (("why",), "window"))
        self.assertEqual(result.error_class, "none")

    def test_silent_process_times_out(self):
        result = self.run_fake("route-skill", sleep=60, exit_code=0, timeout=0.5,
                               route_window=None)
        self.assertEqual(result.error_class, "timeout")

    def test_nonzero_exit_after_a_clean_result_is_an_error(self):
        result = self.run_fake("no-route", sleep=0, exit_code=1, timeout=30)
        self.assertEqual(result.exit_status, 1)
        self.assertEqual(result.error_class, "error")

    def test_shell_assertion_can_be_interrupted_with_its_children(self):
        with tempfile.TemporaryDirectory() as tmp:
            results = []
            worker = threading.Thread(target=lambda: results.append(
                run_evals._run_shell("sleep 3", Path(tmp), {"PATH": os.defpath})))
            worker.start()
            deadline = time.monotonic() + 2
            while not run_evals._live and time.monotonic() < deadline:
                time.sleep(0.01)
            run_evals.kill_live_runs()
            worker.join(1)
            self.assertFalse(worker.is_alive())
            self.assertIsNotNone(results[0][1])
            self.assertFalse(run_evals._live)

    def test_interrupt_stops_live_runs(self):
        # What the SIGINT handler does before cleanup unwinds.
        results = []
        worker = threading.Thread(target=lambda: results.append(
            self.run_fake("window", sleep=60, exit_code=0, timeout=60, route_window=None)))
        worker.start()
        deadline = time.monotonic() + 10
        while not run_evals._live and time.monotonic() < deadline:
            time.sleep(0.05)
        run_evals.kill_live_runs()
        worker.join(15)
        self.assertFalse(worker.is_alive())
        self.assertEqual(results[0].error_class, "error")

    def test_sigterm_and_sighup_stop_the_runner_like_sigint(self):
        # Runs start their own session, so only the runner's handler can reach
        # them; a SIGTERM or SIGHUP that skipped it would orphan them.
        saved = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
        self.addCleanup(lambda: [signal.signal(s, h) for s, h in saved.items()])
        self.addCleanup(run_evals._stopping.clear)
        run_evals.install_stop_handlers()
        for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal=signum.name):
                run_evals._stopping.clear()
                with self.assertRaises(KeyboardInterrupt):
                    os.kill(os.getpid(), signum)
                    time.sleep(1)  # the handler runs between bytecodes
                self.assertTrue(run_evals._stopping.is_set())

    def test_clean_exit_after_a_result_counts(self):
        result = self.run_fake("no-route", sleep=0, exit_code=0, timeout=30)
        self.assertEqual((result.exit_status, result.error_class), (0, "none"))


class ClassifyTest(unittest.TestCase):
    def test_timeout_wins_over_everything(self):
        self.assertEqual(run_evals.classify("eof", False, -15, timed_out=True), "timeout")

    def test_killed_at_a_route_is_not_an_error(self):
        self.assertEqual(run_evals.classify("route", False, 143, timed_out=False), "none")

    def test_nonzero_exit_after_a_result_is_an_error(self):
        self.assertEqual(run_evals.classify("result", False, 1, timed_out=False), "error")

    def test_stream_ending_without_a_result_is_an_error(self):
        self.assertEqual(run_evals.classify("eof", False, 0, timed_out=False), "error")


class LoadEnvTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / ".env"

    def tearDown(self):
        self.dir.cleanup()

    def test_reads_pairs_skipping_comments_and_blank_lines(self):
        self.path.write_text("# a comment\n\nFOO=bar\n  # indented comment\nBAZ = qux \n")
        self.assertEqual(run_evals.load_env(self.path), {"FOO": "bar", "BAZ": "qux"})

    def test_strips_matching_quotes(self):
        self.path.write_text("A=\"double\"\nB='single'\nC=\"unbalanced\nD=in\"side\n")
        self.assertEqual(
            run_evals.load_env(self.path),
            {"A": "double", "B": "single", "C": "\"unbalanced", "D": "in\"side"},
        )

    def test_value_keeps_its_own_equals_signs(self):
        self.path.write_text("K=a=b==\n")
        self.assertEqual(run_evals.load_env(self.path), {"K": "a=b=="})

    def test_missing_file_is_empty_not_an_error(self):
        self.assertEqual(run_evals.load_env(self.path), {})

    def test_environment_wins_over_the_file(self):
        self.path.write_text("CLAUDE_CODE_OAUTH_TOKEN=from-file\n")
        auth = run_evals.resolve_auth({"CLAUDE_CODE_OAUTH_TOKEN": "from-env"}, self.path)
        self.assertEqual(auth, {"CLAUDE_CODE_OAUTH_TOKEN": "from-env"})

    def test_file_supplies_auth_when_the_environment_has_none(self):
        self.path.write_text("ANTHROPIC_API_KEY='from-file'\n")
        self.assertEqual(run_evals.resolve_auth({}, self.path), {"ANTHROPIC_API_KEY": "from-file"})

    def test_empty_values_are_not_auth(self):
        self.path.write_text("CLAUDE_CODE_OAUTH_TOKEN=\n")
        self.assertIsNone(run_evals.resolve_auth({"ANTHROPIC_API_KEY": ""}, self.path))


class StubCLIs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.enterContext(patch.dict(os.environ, {
            "PATH": f"{tmp.name}:{os.defpath}", "ANTHROPIC_API_KEY": "claude-placeholder",
            "CODEX_API_KEY": "codex-placeholder"}, clear=True))
        self.stub("claude", "exit 1")
        self.stub("codex", "exit 1")

    def stub(self, name, body):
        path = self.directory / name
        path.write_text(f"""#!/bin/sh
if [ "$1" = --version ]; then
    echo {name}-test
    exit 0
fi
if [ "$1" = exec ] && [ "$2" = --help ]; then
    echo --json --ephemeral --strict-config --ignore-rules --no-subagents --no-read-memories \
         --skip-git-repo-check --web-search --sandbox --model --effort
    exit 0
fi
set -eu
{body}
""")
        path.chmod(0o755)


class RunnerPlanTest(StubCLIs):
    def invoke(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            code = run_evals.run(run_evals.parse_args([
                "--base", "HEAD", "--env-file", str(self.directory / "missing"), *args]))
        return code, out.getvalue() + err.getvalue()

    def test_subscription_ignores_exported_key_and_isolates_login(self):
        os.environ["CODEX_HOME"] = str(self.directory / "personal")
        self.stub("codex", f"""
test -z "${{CODEX_API_KEY-}}"
test "$(readlink "$CODEX_HOME/auth.json")" = "{self.directory}/personal/auth.json"
test ! -e "$CODEX_HOME/personal"
if [ "$1" = login ]; then echo 'Logged in using ChatGPT' >&2; exit 0; fi
test -f "$CODEX_HOME/skills/why/SKILL.md"
echo '{{"type":"turn.completed"}}'
""")
        code, output = self.invoke("--harness", "codex", "--only", "routing/why", "--runs", "1")
        self.assertEqual(code, 0, output)
        self.assertEqual(output.count("fail (route: none)"), 2, output)

    def test_subscription_rejects_cached_api_login(self):
        self.stub("codex", "echo 'Logged in using an API key' >&2")
        code, output = self.invoke("--harness", "codex", "--dry-run")
        self.assertEqual(code, 2)
        self.assertIn("codex login", output)

    def test_dry_run_counts_only_runnable_pairs(self):
        code, output = self.invoke("--harness", "all", "--only", "routing/none-1", "--dry-run",
                                   "--runs", "2", "--claude-model", "sonnet")
        self.assertEqual(code, 0, output)
        for part in ("claude", "sonnet", "codex", "UNSUPPORTED", "invisible skill reads",
                     "4 initial", "20 potential confirmation"):
            self.assertIn(part, output)
        self.assertNotIn("placeholder", output)

    def test_excluded_case_needs_no_authentication_or_calls(self):
        del os.environ["CODEX_API_KEY"]
        code, output = self.invoke("--harness", "codex", "--only", "routing/fork", "--dry-run")
        self.assertEqual(code, 0, output)
        self.assertIn("routing/fork N/A", output)
        self.assertIn("0 initial", output)

    def test_auto_no_changes_skips_auth_but_only_selects_applicable_harnesses(self):
        with patch.object(run_evals, "affected_harnesses", return_value={}):
            code, output = self.invoke("--dry-run")
            self.assertEqual(code, 0)
            self.assertIn("No affected", output)
            code, output = self.invoke("--dry-run", "--only", "routing/why", "--codex-auth", "api-key")
            self.assertEqual(code, 0, output)
            self.assertIn("12 initial", output)
            self.assertIn("40 potential confirmation", output)

    def test_ambiguous_model_is_rejected_before_execution(self):
        for options in [("--harness", "all"), ("--harness", "codex", "--codex-model", "other")]:
            code, output = self.invoke(*options, "--model", "ambiguous", "--dry-run")
            self.assertEqual(code, 2)
            self.assertIn("--model", output)

    def test_codex_only_uses_env_file_fallback_and_no_claude_auth(self):
        del os.environ["CODEX_API_KEY"]
        code, output = self.invoke("--dry-run", "--harness", "codex", "--only", "routing/why", "--codex-auth", "api-key")
        self.assertEqual(code, 2)
        self.assertIn("CODEX_API_KEY", output)
        path = self.directory / "placeholders"
        path.write_text("CODEX_API_KEY=file-placeholder\nANTHROPIC_API_KEY=unused\n")
        args = run_evals.parse_args(["--base", "HEAD", "--harness", "codex", "--env-file",
                                     str(path), "--only", "routing/why", "--model", "gpt",
                                     "--codex-effort", "low", "--codex-auth", "api-key"])
        setup = run_evals.preflight(ROOT, args, os.environ)
        self.assertEqual(setup.plans["codex"].options,
                         h.Options("gpt", "low", {"CODEX_API_KEY": "file-placeholder"}))
        os.environ["CODEX_API_KEY"] = "env-placeholder"
        setup = run_evals.preflight(ROOT, args, os.environ)
        self.assertEqual(setup.plans["codex"].options.auth, {"CODEX_API_KEY": "env-placeholder"})

    def test_invalid_coverage_stops_before_execution(self):
        def invalid(root, cases):
            self.assertEqual(set(cases), {"claude", "codex"})
            raise ValueError("inventory mismatch")

        with patch("eval_coverage.validate_coverage", side_effect=invalid):
            code, output = self.invoke("--harness", "claude")
        self.assertEqual(code, 2)
        self.assertIn("inventory mismatch", output)

    def test_invalid_revision_configuration_is_a_setup_error(self):
        with patch.object(run_evals.CodexHarness, "prepare", side_effect=ValueError("bad link")):
            code, output = self.invoke("--harness", "codex", "--only", "routing/why", "--runs", "1", "--codex-auth", "api-key")
        self.assertEqual(code, 2, output)
        self.assertIn("bad link", output)

    def test_claude_fixture_python_is_confined_by_profile(self):
        canary = self.directory / "outside"
        canary.write_text("untouched")
        os.environ["UNRELATED_TOKEN"] = "placeholder"
        self.stub("claude", f"""
test -r "$HOME/.claude/skills/why/SKILL.md"
git status --porcelain
python3 - <<'PYTHON'
import os, json
from pathlib import Path
def writable(path):
    try:
        Path(path).write_text("changed")
        return True
    except OSError:
        return False
print(json.dumps(dict(type="result", result=str([
    Path("{canary}").exists(), writable("{canary}"), "UNRELATED_TOKEN" in os.environ,
    writable("file"), writable(".git/probe")]))))
PYTHON
""")
        for profile, writes in [("read-only", "False, False"), ("workspace-write", "True, False"),
                                ("git-write", "True, True")]:
            with self.subTest(profile=profile):
                case = h.BehaviorCase("behavior/check", "test", (), 5, False, (), None, profile)
                plan = claude_plan([case])
                outcome = run_evals.run_one(case, run_evals.Side("head", ROOT), plan, 1)
                self.assertTrue(outcome.verdict.passed, outcome.verdict.detail)
                self.assertEqual(outcome.result.final_text, f"[False, False, False, {writes}]")
        self.assertEqual(canary.read_text(), "untouched")

    def test_claude_can_commit_and_assertions_can_test_the_committed_fixture(self):
        self.stub("claude", """
cat > test_example.py <<'PYTHON'
import unittest
from pathlib import Path
class Example(unittest.TestCase):
    def test_fixture(self):
        self.assertTrue(Path(".git").is_dir())
PYTHON
git add test_example.py
git commit -qm "test fixture"
echo '{"type":"result","result":"ok"}'
""")
        case = h.BehaviorCase("behavior/check", "test", (), 5, False, (
            {"shell": {"run": "git log -1 --format=%s", "match": ["^test fixture$"]}},
            {"shell": {"run": "python3 -m unittest 2>&1", "match": ["(?m)^OK$"]}},
            {"shell": {"run": "if touch changed 2>/dev/null; then exit 1; fi; echo clean",
                       "match": ["^clean$"]}},
        ), None, "git-write")
        outcome = run_evals.run_one(case, run_evals.Side("head", ROOT), claude_plan([case]), 1)
        self.assertTrue(outcome.verdict.passed, outcome.verdict.detail)

    def test_codex_shell_assertions_and_retained_evidence_are_credential_free(self):
        self.stub("codex", """
cat <<EOF
{"type":"item.completed","item":{"id":"a","type":"agent_message","phase":"final_answer","text":"$CODEX_API_KEY"}}
{"type":"turn.completed"}
EOF
""")
        case = h.BehaviorCase("behavior/check", "prompt", (), 5, False, (
            {"shell": {"run": 'test -z "$ANTHROPIC_API_KEY$CODEX_API_KEY$CLAUDE_CODE_OAUTH_TOKEN" && echo clean',
                       "match": ["^clean$"]}},
        ), None)
        plan = run_evals.Plan(run_evals.CodexHarness(),
                              h.Options(auth={"CODEX_API_KEY": "codex-placeholder"}),
                              [case], [], {}, {})
        outcome = run_evals.run_one(case, run_evals.Side("head", ROOT), plan, 1)
        self.assertTrue(outcome.verdict.passed, outcome.verdict.detail)
        self.assertEqual(outcome.result.actions[0].subject, "<REDACTED>")
        self.assertNotIn("codex-placeholder", repr(outcome))

    def test_both_clis_get_private_homes_only_their_key_and_live_parser_paths(self):
        paths = []
        for name in ("claude", "codex"):
            if name == "claude":
                body = """
test "$ANTHROPIC_API_KEY" = claude-placeholder
test -z "${CODEX_API_KEY-}"
echo '{"type":"assistant","message":{"content":[{"type":"tool_use","name":"Skill","input":{"skill":"why"}}]}}'
echo '{"type":"result","result":"ok"}'
"""
            else:
                body = """
test "$CODEX_API_KEY" = codex-placeholder
test -z "${ANTHROPIC_API_KEY-}"
cat <<EOF
{"type":"item.started","item":{"id":"a","type":"command_execution"}}
{"type":"item.completed","item":{"id":"a","type":"command_execution","command":"cat $CODEX_HOME/skills/why/SKILL.md","status":"completed","exit_code":0}}
{"type":"turn.completed"}
EOF
"""
            self.stub(name, body)
        before = git_out(ROOT, "worktree", "list", "--porcelain").count("/evals-base-")
        popen = subprocess.Popen

        def record(argv, *args, **kwargs):
            if kwargs.get("start_new_session"):
                self.assertFalse(run_evals._live)
                paths.extend([Path(kwargs["env"]["HOME"]), kwargs["cwd"]])
            return popen(argv, *args, **kwargs)

        with patch("subprocess.Popen", side_effect=record):
            code, output = self.invoke("--harness", "all", "--only", "routing/why",
                                       "--jobs", "1", "--runs", "2", "--codex-auth", "api-key")
        self.assertEqual(code, 0, output)
        self.assertEqual(output.count("pass (route: why)"), 8, output)
        self.assertEqual(len(paths), 16)
        self.assertEqual(len(set(paths)), 16)
        self.assertFalse(any(path.exists() for path in paths))
        self.assertEqual(before, git_out(ROOT, "worktree", "list", "--porcelain").count("/evals-base-"))


class OfflineSuite(StubCLIs):
    """A tiny suite with distinct base and dirty head skills for the real CLI."""

    def setUp(self):
        super().setUp()
        self.root = self.directory / "suite"
        self.tmp = self.directory / "tmp"
        self.tmp.mkdir()
        os.environ.update(HOME=str(self.directory), TMPDIR=str(self.tmp))
        scripts = self.root / "scripts"
        scripts.mkdir(parents=True)
        for source in SCRIPTS.glob("*.py"):
            if not source.name.startswith("test_"):
                shutil.copyfile(source, scripts / source.name)
        self.skill = self.root / "skills/probe/SKILL.md"
        self.skill.parent.mkdir(parents=True)
        self.skill.write_text("base")
        claude = self.root / "platforms/claude"
        claude.mkdir(parents=True)
        (claude / "CLAUDE.md").touch()
        self.settings = claude / "settings.json.example"
        self.settings.write_text("{}")
        codex = self.root / "platforms/codex"
        (codex / "skills").mkdir(parents=True)
        (codex / "AGENTS.md").touch()
        (codex / "skills/probe").symlink_to("../../../skills/probe")
        self.case = self.root / "evals/behavior/probe/case.yaml"
        self.case.parent.mkdir(parents=True)
        (self.root / "evals/routing.yaml").write_text("[]")
        (self.root / "evals/coverage.yaml").write_text(
            "behavior/probe: {claude: portable, codex: portable}")
        self.case.write_text("""
prompt: Check the probe.
assert:
  - final_text: {match: ['^ok']}
  - shell:
      run: 'test -z "$ANTHROPIC_API_KEY$CLAUDE_CODE_OAUTH_TOKEN$CODEX_API_KEY" && echo clean'
      match: ['^clean$']
""")
        git_out(self.root, "init", "-q")
        git_out(self.root, "add", ".")
        git_out(self.root, "-c", "user.name=evals", "-c", "user.email=evals@example.org",
                "commit", "-qm", "base")
        self.skill.write_text("head")
        self.findings = self.directory / "findings.json"
        self.command = [sys.executable, "-B", str(scripts / "run-evals.py"), "--base", "HEAD",
                        "--env-file", str(self.directory / "missing"), "--findings", str(self.findings), "--codex-auth", "api-key"]

    def assert_clean(self):
        self.assertEqual(list(self.tmp.iterdir()), [])
        self.assertEqual(git_out(self.root, "worktree", "list", "--porcelain").count("worktree "), 1)


class OfflineRunnerTest(OfflineSuite):

    def test_only_claude_confirms_a_dirty_head_regression_and_triage_agrees(self):
        self.stub("claude", """
revision=$(cat "$CLAUDE_CONFIG_DIR/skills/probe/SKILL.md")
answer=ok
if [ "$revision" = head ]; then answer=wrong; fi
cat <<EOF
{"type":"result","result":"$answer $revision $ANTHROPIC_API_KEY"}
EOF
""")
        self.stub("codex", """
revision=$(cat "$CODEX_HOME/skills/probe/SKILL.md")
cat <<EOF
{"type":"item.completed","item":{"id":"a","type":"agent_message","phase":"final_answer","text":"ok $revision $CODEX_API_KEY"}}
{"type":"turn.completed"}
EOF
""")
        result = subprocess.run(self.command, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 1, result.stderr)
        data = json.loads(self.findings.read_text())
        self.assertNotIn("placeholder", result.stdout + result.stderr + self.findings.read_text())
        self.assertTrue(data["head"]["dirty"])
        self.assertTrue(check_eval_report.has_report(result.stdout, {"claude", "codex"}))
        self.assertEqual(data["comparisons"], {"behavior/probe": "CLAUDE GAP"})
        self.assertIn("CLAUDE GAP `behavior/probe`", result.stdout)
        for name, count, status, head in (("claude", 13, "REGRESSION", "0/13"),
                                          ("codex", 3, "PASS", "3/3")):
            [case] = data["harnesses"][name]["cases"]
            self.assertEqual((case["status"], case["base"], case["head"]),
                             (status, f"{count}/{count}", head))
            self.assertIn(f"| `behavior/probe` | {count}/{count} | {head} | {status} |", result.stdout)
            self.assertEqual(len(case["runs"]), 2 * count)
            for run in case["runs"]:
                [action] = run["actions"]
                self.assertEqual(action["kind"], "final_response")
                self.assertIn(f" {run['side']} <REDACTED>", action["subject"])
        [legacy] = data["cases"]
        self.assertEqual(legacy["status"], "REGRESSION")
        self.assertEqual(len(legacy["runs"]), 26)
        self.assertEqual(legacy["runs"][-1]["evidence"]["final_text"], "wrong head <REDACTED>")
        self.assert_clean()

    def test_missing_codex_response_evidence_invalidates_full_report(self):
        self.stub("claude", """echo '{"type":"result","result":"ok"}'""")
        self.stub("codex", """echo '{"type":"turn.completed"}'""")
        result = subprocess.run(self.command, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 2, result.stderr)
        data = json.loads(self.findings.read_text())
        [case] = data["harnesses"]["codex"]["cases"]
        self.assertEqual(case["status"], "UNSUPPORTED")
        self.assertIn("final_response", case["unsupported"])
        self.assertTrue(all(not run["counted"] for run in case["runs"]))
        self.assertEqual(data["comparisons"]["behavior/probe"], "NOT COMPARABLE")
        self.assertFalse(data["full"])
        self.assertFalse(check_eval_report.has_report(result.stdout, {"claude", "codex"}))
        self.assert_clean()

    def blocking_stubs(self):
        # A surviving child would hold the stream open past communicate's deadline.
        self.stub("claude", "touch started; sleep 30 & wait")
        self.stub("codex", f"sleep 30 & echo $$ >> '{self.directory}/codex.pids'; wait")

    def assert_stopped(self, name, count):
        pids = (self.directory / f"{name}.pids").read_text().splitlines()
        self.assertEqual(len(pids), count)
        for pid in pids:
            with self.assertRaises(ProcessLookupError):
                os.kill(int(pid), 0)

    def test_timeout_counts_as_failure_and_reaps_both_sides(self):
        self.blocking_stubs()
        self.case.write_text(self.case.read_text() + "timeout: 1\n")
        result = subprocess.run([*self.command, "--harness", "codex", "--runs", "2"],
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr.count("fail (timeout)"), 4)
        self.assertIn("| `behavior/probe` | 0/2 | 0/2 | FAIL |", result.stdout)
        self.assert_stopped("codex", 4)
        self.assert_clean()

    def test_interrupt_reaps_both_harnesses_and_removes_the_base_worktree(self):
        self.blocking_stubs()
        self.case.write_text(self.case.read_text() + "permissions: workspace-write\n")
        with subprocess.Popen([*self.command, "--runs", "1"], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) as runner:
            try:
                deadline = time.monotonic() + 10
                while runner.poll() is None and time.monotonic() < deadline:
                    if (len(list(self.tmp.glob("evals-run-*/started"))) == 2 and
                            (self.directory / "codex.pids").exists() and
                            len((self.directory / "codex.pids").read_text().splitlines()) == 2):
                        break
                    time.sleep(0.02)
                # PIDs inside the Claude namespace have no meaning on the host.
                wrappers = subprocess.check_output(
                    ["pgrep", "-P", str(runner.pid), "-x", "bwrap"], text=True).splitlines()
                runner.send_signal(signal.SIGINT)
                _, error = runner.communicate(timeout=15)
            finally:
                if runner.poll() is None:
                    runner.kill()
        self.assertEqual(runner.returncode, 130, error)
        self.assertEqual(len(wrappers), 2)
        for pid in wrappers:
            with self.assertRaises(ProcessLookupError):
                os.kill(int(pid), 0)
        self.assert_stopped("codex", 2)
        self.assert_clean()

    def test_invalid_head_settings_leave_no_config_or_base_checkout(self):
        self.settings.write_text("{")
        result = subprocess.run(self.command, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("Expecting property name", result.stderr)
        self.assert_clean()


class PreflightTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.head = Path(tmp.name) / "suite"
        self.head.mkdir()
        identity = ["-c", "user.name=evals", "-c", "user.email=evals@localhost"]
        for args in (["init", "-q"], [*identity, "commit", "-q", "--allow-empty", "-m", "base"]):
            subprocess.run(["git", "-C", str(self.head), *args], check=True, capture_output=True)
        # A stand-in claude on PATH, so the checks after it are reachable on a
        # machine without Claude Code.
        bin_dir = Path(tmp.name) / "bin"
        bin_dir.mkdir()
        (bin_dir / "claude").write_text("#!/bin/sh\n")
        (bin_dir / "claude").chmod(0o755)
        path = patch.dict(os.environ, {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"})
        path.start()
        self.addCleanup(path.stop)
        self.no_env_file = Path(tmp.name) / "missing.env"
        self.auth = {"ANTHROPIC_API_KEY": "placeholder"}
        (self.head / "evals").mkdir()
        (self.head / "evals/routing.yaml").write_text("- prompt: hi\n  expect: none\n")
        (self.head / "evals/coverage.yaml").write_text(
            "routing/none: {claude: portable, codex: {unsupported: incomplete visibility}}\n")

    def check_setup(self, auth, base="HEAD"):
        args = run_evals.parse_args(["--base", base, "--harness", "claude",
                                     "--env-file", str(self.no_env_file)])
        return run_evals.preflight(self.head, args, auth)

    def test_missing_claude_is_a_setup_error(self):
        with patch.object(run_evals.shutil, "which", return_value=None):
            self.assertIn("claude is not on PATH", self.check_setup(self.auth).problems[0])

    def test_missing_auth_is_a_setup_error_naming_setup_token(self):
        self.assertIn("claude setup-token", self.check_setup({}).problems[0])

    def test_unresolvable_base_is_a_setup_error(self):
        with self.assertRaisesRegex(eval_results.SetupError, "--base no-such-ref"):
            self.check_setup(self.auth, "no-such-ref")

    def test_resolvable_base_yields_its_sha_and_the_auth(self):
        setup = self.check_setup(self.auth)
        self.assertEqual(setup.base_sha, git_out(self.head, "rev-parse", "HEAD").strip())
        self.assertEqual(setup.plans["claude"].options.auth, self.auth)

    def test_run_exits_2_on_a_setup_error(self):
        args = argparse.Namespace(only=None, base="no-such-ref", env_file=self.no_env_file,
                                  runs=1, jobs=1, model=None, out=None)
        with patch.dict(os.environ, self.auth), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(run_evals.run(args), 2)
        self.assertIn("--base no-such-ref", err.getvalue())


class ChildEnvTest(unittest.TestCase):
    def test_strips_inherited_claude_variables_and_sets_config_and_auth(self):
        parent = {"PATH": "/usr/bin", "CLAUDECODE": "1", "CLAUDE_EFFORT": "high",
                  "CLAUDE_CODE_SESSION_ID": "abc", "CLAUDE_CONFIG_DIR": "/elsewhere"}
        env = run_evals.child_env(Path("/cfg"), Path("/home-tmp"),
                                  {"CLAUDE_CODE_OAUTH_TOKEN": "t"}, parent)
        self.assertEqual(env, {"PATH": "/usr/bin", "CLAUDE_CONFIG_DIR": "/cfg",
                               "HOME": "/home-tmp", "CLAUDE_CODE_OAUTH_TOKEN": "t"})

    def test_assertion_env_has_the_runs_home_and_config_but_no_auth(self):
        parent = {"PATH": "/usr/bin", "ANTHROPIC_API_KEY": "inherited",
                  "CLAUDE_CODE_OAUTH_TOKEN": "inherited", "GIT_DIR": "/outer/.git"}
        env = run_evals.assertion_env(Path("/cfg"), Path("/home-tmp"), parent)
        self.assertEqual(env, {"PATH": "/usr/bin", "CLAUDE_CONFIG_DIR": "/cfg",
                               "HOME": "/home-tmp"})

    def test_strips_inherited_git_variables(self):
        # A runner started from a hook or `git rebase -x` carries these; a
        # /commit run would otherwise act on the outer repository.
        parent = {"PATH": "/usr/bin", "GIT_DIR": "/outer/.git",
                  "GIT_INDEX_FILE": "/outer/.git/index", "GIT_WORK_TREE": "/outer"}
        env = run_evals.child_env(Path("/cfg"), Path("/home-tmp"), {}, parent)
        self.assertEqual(env, {"PATH": "/usr/bin", "CLAUDE_CONFIG_DIR": "/cfg",
                               "HOME": "/home-tmp"})


class ClaudeCommandTest(unittest.TestCase):
    def test_prompt_follows_p_and_allowed_tools_come_last(self):
        cmd = run_evals.claude_command("hi", allowed_tools=["Read", "Edit"], model="m")
        self.assertEqual(cmd[:3], ["claude", "-p", "hi"])
        self.assertEqual(cmd[-3:], ["--allowedTools", "Read", "Edit"])
        for flag in ("--strict-mcp-config", "--include-partial-messages", "--verbose"):
            self.assertIn(flag, cmd)
        self.assertEqual(cmd[cmd.index("--model") + 1], "m")
        self.assertEqual(cmd[cmd.index("--permission-mode") + 1], "acceptEdits")

    def test_omits_optional_flags(self):
        cmd = run_evals.claude_command("hi")
        for flag in ("--agent", "--model", "--allowedTools"):
            self.assertNotIn(flag, cmd)


class BuildConfigTest(unittest.TestCase):
    def build(self, root: Path) -> Path:
        cfg = run_evals.build_config(root)
        self.addCleanup(run_evals.remove_tree, cfg)
        return cfg

    def test_working_tree_config_links_the_claude_platform(self):
        cfg = self.build(ROOT)
        self.assertEqual(stat.S_IMODE(cfg.stat().st_mode), 0o700)
        for name in ("agents", "CLAUDE.md"):
            link = cfg / name
            self.assertTrue(link.is_symlink(), name)
            self.assertEqual(link.resolve(), (ROOT / "platforms/claude" / name).resolve())
        self.assertFalse((cfg / "commands").exists())

    def test_every_skill_link_resolves_to_a_skill(self):
        skills = self.build(ROOT) / "skills"
        self.assertFalse(skills.is_symlink())
        names = sorted(p.name for p in skills.iterdir())
        self.assertIn("debugging-methodology", names)
        self.assertNotIn("synced", names)
        for name in names:
            self.assertTrue((skills / name / "SKILL.md").is_file(), name)

    def test_settings_disable_the_builtin_plugins_and_keep_the_deny_list(self):
        settings = json.loads((self.build(ROOT) / "settings.json").read_text())
        self.assertEqual(settings["enabledPlugins"], {
            "cc-plugin-plugin-authoring@builtin": False,
            "cc-plugin-agents-md@builtin": False,
            "cc-plugin-telemetry@builtin": False,
            "cc-plugin-privacy@builtin": False,
            "cc-plugin-verbs@builtin": False,
            "cc-plugin-flag@builtin": False,
            "cc-plugin-flag-gate@builtin": False,
        })
        self.assertIn("Read(**/.env)", settings["permissions"]["deny"])

    def test_ignored_skills_are_excluded_but_new_untracked_ones_are_kept(self):
        # Head is the working tree with uncommitted edits, so a skill not yet
        # added is part of it; gitignored skills/synced/ is not.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for path, body in {
                ".gitignore": "skills/synced/\n",
                "platforms/claude/agents/a.md": "a",
                "platforms/claude/commands/c.md": "c",
                "platforms/claude/CLAUDE.md": "index",
                "platforms/claude/settings.json.example": '{"enabledPlugins": {"x@y": true}}',
                "skills/tracked/SKILL.md": "t",
                "skills/synced/skill-creator/SKILL.md": "s",
                "skills/untracked/SKILL.md": "u",
            }.items():
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(body)
            git = ["git", "-C", tmp]
            subprocess.run([*git, "init", "-q"], check=True)
            subprocess.run([*git, "add", ".gitignore", "platforms", "skills/tracked"], check=True)
            cfg = self.build(root)
            names = sorted(p.name for p in (cfg / "skills").iterdir())
            # A base from before commands became skills still links its commands.
            self.assertTrue((cfg / "commands" / "c.md").is_file())
        self.assertEqual(names, ["tracked", "untracked"])

    def test_side_home_links_dot_claude_to_its_config_and_both_are_removed(self):
        with run_evals.ClaudeHarness().prepare(ROOT) as side:
            self.assertTrue((side.home / ".claude").is_symlink())
            self.assertEqual((side.home / ".claude").resolve(), side.config.resolve())
            self.assertTrue((side.home / ".claude" / "skills" / "why" / "SKILL.md").is_file())
        self.assertFalse(side.home.exists())
        self.assertFalse(side.config.exists())


# --- Task 3: cases, fixtures, assertions, scoring, report ------------------


def call(name: str, parent: str | None = None, **tool_input) -> object:
    return run_evals.ToolCall(name, tool_input, parent)


def run_result(*calls, final_text: str = "", error_class: str = "none",
               routes: tuple[str, ...] = (), plugins: tuple[str, ...] = ()) -> object:
    return h.RunResult(
        capabilities=h.Capabilities(actions=frozenset({"final_response"}),
                                    complete_routing=True, native_tools=True),
        tool_calls=tuple(calls), routes=routes, final_text=final_text, stop="result",
        exit_status=0, error_class=error_class, plugins=plugins, model="claude-sonnet-5-5",
    )


def git_out(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                          text=True, check=True).stdout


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
                    case, = run_evals.load_cases(root)
                    argv = run_evals.ClaudeHarness().command(case, config, h.Options()).argv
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
        route, behavior = run_evals.load_cases(root, "codex")
        self.assertEqual((route.id, route.prompt), ("routing/none-2", "custom"))
        self.assertEqual(behavior.permissions, "read-only")
        self.assertEqual(behavior.allowed_tools, ())
        self.assertEqual(behavior.asserts, ({"no_paths": ["unexpected"]},
                                          {"final_text": {"match": ["ok"]}}))
        _, route, behavior = run_evals.load_cases(root)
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
        first, second = run_evals.load_cases(root, "codex")
        self.assertEqual(first.prompt, "Run $commit and $security. Keep /tmp/commit /commit/x "
                         "https://example.com/commit /unknown /why")
        self.assertEqual(second.prompt, "Explain /commit")
        self.assertEqual(run_evals.load_cases(root, "claude")[1].prompt, "/commit")

    def test_per_harness_assertions_can_supply_all_effective_checks(self):
        root = self.write_suite("[]", """
prompt: investigate
overrides:
  claude:
    assert: [{action_called: 'agent_start:reviewer'}]
  codex:
    assert: [{action_not_called: [file_edit]}, {order: {first: 'shell:run', before: file_edit}}]
""")
        self.assertEqual(len(run_evals.load_cases(root, "codex")[0].asserts), 2)
        self.assertEqual(len(run_evals.load_cases(root)[0].asserts), 1)

    def test_bad_matchers_fail_before_execution(self):
        for assertion in ({"action_called": "shells"}, {"action_called": "shell:["},
                          {"action_called": []}, {"action_not_called": []},
                          {"action_not_called": ["file_read:"]},
                          {"order": {"first": "shell", "before": "Edit"}},
                          {"order": {"first": "shells", "before": "file_change"}},
                          {"order": {"first": "shell", "before": "file_edit", "typo": 1}}):
            with self.subTest(assertion=assertion):
                self.assertIsNotNone(run_evals.assertion_problem(assertion))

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
                    run_evals.load_cases(root)
        root = self.write_suite("[]", "prompt: hi\noverrides: {claude: {assert: [{no_paths: [x]}]}}")
        with self.assertRaisesRegex(eval_results.SetupError, "codex"):
            run_evals.load_cases(root)

    def test_routing_ids_name_the_target_and_number_only_repeats(self):
        self.assertEqual(
            run_evals.routing_ids(["why", "none", "debugger", "none"]),
            ["routing/why", "routing/none-1", "routing/debugger", "routing/none-2"],
        )

    def test_the_suites_cases_load_with_unique_ids(self):
        cases = run_evals.load_cases(ROOT)
        ids = [c.id for c in cases]
        self.assertEqual(len(ids), len(set(ids)))
        routing = {c.id: c for c in cases if isinstance(c, run_evals.RoutingCase)}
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
        behavior = {c.id: c for c in cases if isinstance(c, run_evals.BehaviorCase)}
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
        cases = run_evals.load_cases(ROOT)
        self.assertEqual(len(run_evals.select(cases, "behavior/*")), 24)
        self.assertEqual(len(run_evals.select(cases, "routing/none-*")), 12)
        self.assertEqual([c.id for c in run_evals.select(cases, "routing/why")], ["routing/why"])
        self.assertEqual(len(run_evals.select(cases, None)), len(cases))

    def test_only_matching_nothing_is_a_setup_error(self):
        with self.assertRaises(eval_results.SetupError):
            run_evals.select(run_evals.load_cases(ROOT), "routing/no-such-target")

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
        first, second = run_evals.load_cases(root)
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
                    run_evals.load_cases(root)

    def test_routing_fixture_without_before_is_a_setup_error(self):
        root = self.write_suite("- prompt: hi\n  expect: why\n  fixture: fixtures/repo\n")
        self.write_fixture(root, "fixtures/repo", before=False)
        with self.assertRaisesRegex(eval_results.SetupError, "routing.yaml entry 1: .*before/"):
            run_evals.load_cases(root)

    def test_missing_routing_fixture_is_a_setup_error(self):
        root = self.write_suite("- prompt: hi\n  expect: why\n  fixture: no/such/dir\n")
        with self.assertRaisesRegex(eval_results.SetupError, "routing.yaml entry 1: .*no/such/dir"):
            run_evals.load_cases(root)

    def test_routing_entry_with_two_target_keys_is_a_setup_error(self):
        root = self.write_suite("- prompt: hi\n  expect: why\n  any_of: [why]\n")
        with self.assertRaisesRegex(eval_results.SetupError, "routing.yaml entry 1"):
            run_evals.load_cases(root)

    def test_unknown_routing_key_is_a_setup_error(self):
        # A misspelled fixture would otherwise run in an empty dir and read as a gap.
        root = self.write_suite("- prompt: hi\n  expect: why\n  fixutre: fixtures/repo\n")
        with self.assertRaisesRegex(eval_results.SetupError, "routing.yaml entry 1: unknown keys.*fixutre"):
            run_evals.load_cases(root)

    def test_a_link_to_a_fixture_is_rejected_even_when_its_contents_are_regular(self):
        root = self.write_suite("- {prompt: hi, expect: none, fixture: alias}")
        self.write_fixture(root, "real")
        (root / "evals" / "alias").symlink_to("real")
        with self.assertRaisesRegex(eval_results.SetupError, "symlink"):
            run_evals.load_cases(root)

    def test_symlink_inside_a_routing_fixture_is_a_setup_error(self):
        root = self.write_suite("- prompt: hi\n  expect: why\n  fixture: fixtures/repo\n")
        self.write_fixture(root, "fixtures/repo")
        (root / "secret").write_text("token\n")
        (root / "evals" / "fixtures" / "repo" / "before" / "x").symlink_to(root / "secret")
        with self.assertRaisesRegex(eval_results.SetupError, "routing.yaml entry 1: .*symlink"):
            run_evals.load_cases(root)

    def test_symlink_inside_a_behavior_fixture_is_a_setup_error(self):
        root = self.write_suite("[]\n", "prompt: hi\nassert:\n  - tool_not_called: [Write]\n")
        case = next((root / "evals" / "behavior").iterdir())
        after = case / "fixture" / "after"
        (case / "fixture" / "before").mkdir(parents=True)
        after.mkdir(parents=True)
        (after / "y").symlink_to("../../../../../secret")
        with self.assertRaisesRegex(eval_results.SetupError, "symlink"):
            run_evals.load_cases(root)

    def test_unknown_assertion_type_is_a_setup_error(self):
        root = self.write_suite("[]\n", "prompt: hi\nassert:\n  - says_hello: true\n")
        with self.assertRaisesRegex(eval_results.SetupError, "says_hello"):
            run_evals.load_cases(root)

    def test_shell_without_match_or_not_match_is_a_setup_error(self):
        root = self.write_suite("[]\n", "prompt: hi\nassert:\n  - shell: {run: git log}\n")
        with self.assertRaisesRegex(eval_results.SetupError, "behavior/c: shell"):
            run_evals.load_cases(root)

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
                    run_evals.load_cases(root)

    def test_well_formed_prose_assertions_load(self):
        root = self.write_suite("[]\n", "prompt: hi\nassert:\n"
                                "  - prose: {source: final_text, limits: {bold: 2, avg_sentence_words: 35.5}}\n"
                                "  - prose: {source: {shell: git log -1 --format=%B}}\n")
        [case] = run_evals.load_cases(root)
        self.assertEqual(len(case.asserts), 2)

    def test_invalid_regex_is_a_setup_error(self):
        root = self.write_suite("[]\n", "prompt: hi\nassert:\n  - final_text: {match: ['(']}\n")
        with self.assertRaisesRegex(eval_results.SetupError, "behavior/c"):
            run_evals.load_cases(root)

    def test_invalid_order_before_regex_is_a_setup_error(self):
        root = self.write_suite(
            "[]\n", "prompt: hi\nassert:\n  - order: {first: Read, before: 'Edit:('}\n")
        with self.assertRaisesRegex(eval_results.SetupError, "behavior/c: bad regex"):
            run_evals.load_cases(root)

    def test_behavior_fixture_key_names_a_fixture_under_evals(self):
        root = self.write_suite(
            "[]\n", "prompt: hi\nfixture: fixtures/repo\nassert:\n  - tool_not_called: [Write]\n")
        self.write_fixture(root, "fixtures/repo")
        [case] = run_evals.load_cases(root)
        self.assertEqual(case.fixture, (root / "evals" / "fixtures" / "repo").resolve())

    def test_behavior_fixture_key_outside_evals_is_a_setup_error(self):
        root = self.write_suite(
            "[]\n", "prompt: hi\nfixture: ../outside\nassert:\n  - tool_not_called: [Write]\n")
        (root / "outside" / "before").mkdir(parents=True)
        with self.assertRaisesRegex(eval_results.SetupError, "behavior/c: fixture .* under evals/"):
            run_evals.load_cases(root)

    def test_behavior_fixture_key_beside_a_fixture_directory_is_a_setup_error(self):
        root = self.write_suite(
            "[]\n", "prompt: hi\nfixture: fixtures/repo\nassert:\n  - tool_not_called: [Write]\n")
        self.write_fixture(root, "fixtures/repo")
        self.write_fixture(root, "behavior/c/fixture")
        with self.assertRaisesRegex(eval_results.SetupError, "behavior/c: .*fixture/ directory"):
            run_evals.load_cases(root)


class FixtureTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.fixture = Path(tmp.name) / "fixture"
        self.scratch = Path(tmp.name) / "scratch"
        self.scratch.mkdir()
        for path, body in {"before/a.txt": "one\n", "before/sub/c.txt": "c\n",
                           "after/a.txt": "two\n", "after/b.txt": "new\n"}.items():
            (self.fixture / path).parent.mkdir(parents=True, exist_ok=True)
            (self.fixture / path).write_text(body)

    def status(self) -> list[str]:
        return sorted(git_out(self.scratch, "status", "--porcelain").splitlines())

    def test_before_is_exactly_one_commit_with_the_fixed_identity(self):
        run_evals.prepare_fixture(self.fixture, self.scratch, stage=False)
        self.assertEqual(git_out(self.scratch, "rev-list", "--count", "HEAD").strip(), "1")
        self.assertEqual(git_out(self.scratch, "log", "-1", "--format=%an <%ae>").strip(),
                         "evals <evals@localhost>")
        self.assertEqual(git_out(self.scratch, "config", "--local", "user.name").strip(), "evals")
        self.assertEqual(git_out(self.scratch, "show", "HEAD:a.txt"), "one\n")
        self.assertEqual(git_out(self.scratch, "show", "HEAD:sub/c.txt"), "c\n")

    def test_after_overlays_as_unstaged_changes(self):
        run_evals.prepare_fixture(self.fixture, self.scratch, stage=False)
        self.assertEqual(self.status(), [" M a.txt", "?? b.txt"])
        self.assertEqual((self.scratch / "a.txt").read_text(), "two\n")

    def test_after_overlays_as_staged_changes_when_stage_is_set(self):
        run_evals.prepare_fixture(self.fixture, self.scratch, stage=True)
        self.assertEqual(self.status(), ["A  b.txt", "M  a.txt"])

    def test_branch_and_main_leave_feature_checked_out_with_main_moved_on(self):
        for path, body in {"branch/a.txt": "branch\n", "main/d.txt": "later\n"}.items():
            (self.fixture / path).parent.mkdir(parents=True, exist_ok=True)
            (self.fixture / path).write_text(body)
        run_evals.prepare_fixture(self.fixture, self.scratch, stage=False)
        self.assertEqual(git_out(self.scratch, "branch", "--show-current").strip(), "feature")
        self.assertEqual(git_out(self.scratch, "show", "feature:a.txt"), "branch\n")
        self.assertEqual(git_out(self.scratch, "show", "main:d.txt"), "later\n")
        self.assertEqual(git_out(self.scratch, "rev-list", "--count", "main..feature").strip(), "1")
        self.assertEqual(git_out(self.scratch, "rev-list", "--count", "feature..main").strip(), "1")
        self.assertEqual(self.status(), [" M a.txt", "?? b.txt"])

    def test_after_overlay_is_seen_when_fixture_mtimes_are_old(self):
        # A checked-out fixture is older than the commit prepare_fixture makes;
        # a same-size edit must still show up as modified.
        old = time.time() - 60
        for path in self.fixture.rglob("*.txt"):
            os.utime(path, (old, old))
        run_evals.prepare_fixture(self.fixture, self.scratch, stage=False)
        self.assertIn(" M a.txt", self.status())

    def test_no_fixture_is_an_empty_repo_with_identity_and_no_commit(self):
        run_evals.prepare_fixture(None, self.scratch, stage=False)
        self.assertEqual(git_out(self.scratch, "config", "--local", "user.email").strip(),
                         "evals@localhost")
        head = subprocess.run(["git", "-C", str(self.scratch), "rev-parse", "--verify", "HEAD"],
                              capture_output=True)
        self.assertNotEqual(head.returncode, 0)
        self.assertEqual([p.name for p in self.scratch.iterdir()], [".git"])


class PortableAssertionTest(unittest.TestCase):
    def judge(self, assertion, *actions, kinds=("file_edit", "shell"), error="none"):
        case = h.BehaviorCase("behavior/c", "go", (), 60, False, (assertion,), None)
        result = h.RunResult((), (), "", "result", 0, error, (), "", actions,
                             h.Capabilities(actions=frozenset(kinds)))
        return run_evals.judge(case, result, Path("/nonexistent"), {})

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
        parser = run_evals.CodexHarness().parser(case)
        for i, step in enumerate(steps):
            if step.endswith(".py"):
                item = {"type": "file_change", "changes": [{"path": step, "kind": "update"}]}
            else:
                item = {"type": "command_execution", "command": step, "exit_code": 0}
            item.update(id=str(i), status="completed")
            for phase in ("started", "completed"):
                parser.feed(json.dumps({"type": f"item.{phase}", "item": item}))
        parser.feed('{"type":"turn.completed"}')
        return run_evals.judge(case, parser.finish(0, False), ROOT, {})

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
        self.assertTrue(run_evals.judge(case, result, Path("/nonexistent"), {}).unsupported)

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
        return run_evals.check_assertion(assertion, result, self.scratch, dict(os.environ))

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

    def test_debugger_case_counts_only_a_unittest_run_as_the_reproduction(self):
        case = next(c for c in run_evals.load_cases(ROOT) if c.id == "behavior/debugger-phase-0")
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
        case = next(c for c in run_evals.load_cases(ROOT)
                    if c.id == "behavior/reviewer-planted-bug")
        [assertion] = case.asserts
        for text in ("db.py:24", "db.py:25", "`db.py` (line 24)", "db.py:24-25",
                     "line 24 of db.py", "line 25 of db.py"):
            with self.subTest(text=text):
                self.assertIsNone(self.check(assertion, run_result(final_text=text)))
        for text in ("db.py:23", "db.py:245", "line 26 of db.py", "LGTM"):
            with self.subTest(text=text):
                self.assertIsNotNone(self.check(assertion, run_result(final_text=text)))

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
            result = run_evals._run_shell("python3 probe.py", self.scratch,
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


class JudgeTest(unittest.TestCase):
    def routing(self, *targets: str):
        return run_evals.RoutingCase(id="routing/x", prompt="p", targets=frozenset(targets))

    def judge(self, case, result):
        return run_evals.judge(case, result, Path("/nonexistent"), {})

    def test_claude_routes_require_a_successful_read_of_the_selected_skill(self):
        case = self.routing("why")
        adapter = run_evals.ClaudeHarness()
        with adapter.prepare(ROOT) as config:
            for directory, failed, matches in [
                (config.config, False, True), (config.home / ".claude", False, True),
                (config.config, True, False), (Path("/other/.claude"), False, False),
                (Path("/other/evals-cfg-foreign"), False, False),
                (Path("."), False, False),
            ]:
                path = directory / "skills/why/SKILL.md"
                for tool, args in [("Read", {"file_path": str(path)}),
                                   ("Bash", {"command": f"cat {path}"})]:
                    with self.subTest(path=path, tool=tool, failed=failed):
                        parser = adapter.parser(case, config=config)
                        parser.feed(assistant_tool_use(tool, args, parent=None))
                        parser.feed(tool_result(failed=failed))
                        parser.feed('{"type":"result","result":"done"}')
                        result = parser.finish(0, False)
                        self.assertEqual(self.judge(case, result).passed, matches)
                        self.assertEqual(self.judge(self.routing(), result).passed, not matches)
                        self.assertEqual(any(a.kind == "file_read" for a in result.actions), not failed)

    def test_window_waits_for_the_matching_read_result_and_ignores_later_calls(self):
        parser = run_evals.ClaudeParser(3)
        for path in ("app.py", "other.py", "skills/why/SKILL.md"):
            self.assertFalse(parser.feed(assistant_tool_use("Read", {"file_path": path}, None, path)))
        self.assertFalse(parser.feed(tool_result("unrelated")))
        self.assertFalse(parser.feed(assistant_tool_use("Skill", {"skill": "grill"}, None)))
        self.assertTrue(parser.feed(tool_result("skills/why/SKILL.md")))
        result = parser.finish(-15, False)
        self.assertTrue(self.judge(self.routing("why"), result).passed)
        self.assertEqual((result.routes, result.stop, len(result.tool_calls)), (("why",), "window", 3))

    def test_out_of_order_results_credit_only_the_successful_call(self):
        result = run_evals.read_stream([
            assistant_tool_use("Read", {"file_path": "skills/why/SKILL.md"}, None, "read"),
            assistant_tool_use("Bash", {"command": "cat skills/grill/SKILL.md"}, None, "cat"),
            tool_result("cat"),
            tool_result("read", failed=True),
            '{"type":"result","result":"done"}',
        ], 3)
        self.assertFalse(self.judge(self.routing("why"), result).passed)
        self.assertTrue(self.judge(self.routing("grill"), result).passed)

    def test_missing_read_result_cannot_pass_negative_routing(self):
        result = run_evals.read_stream([
            assistant_tool_use("Read", {"file_path": "skills/why/SKILL.md"}, None),
            tool_result("other"),
            '{"type":"result","result":"done"}',
        ], 3)
        self.assertFalse(self.judge(self.routing("why"), result).passed)
        self.assertTrue(self.judge(self.routing(), result).unsupported)

    def test_claude_routing_recordings_preserve_counted_verdicts_and_rate(self):
        # Skill and Read end mid-run, before the Read result arrives.
        # Agent and window stops are clean.
        examples = [
            ("route-skill", ("docker-best-practices",), False, False),
            ("route-read", ("git-conventions",), False, False),
            ("route-agent", ("security-analyst",), True, True),
            ("no-route", (), True, True),
            ("window", ("why",), False, True),
            ("error", (), False, False),
        ]
        verdicts = []
        for name, targets, passed, counted in examples:
            with self.subTest(recording=name):
                verdict = self.judge(self.routing(*targets), read_recording(name))
                self.assertEqual((verdict.passed, verdict.counted), (passed, counted))
                verdicts.append(verdict)
        rate = run_evals.Rate.of(verdicts)
        self.assertEqual(rate, run_evals.Rate(passes=2, counted=3, errors=3))
        self.assertTrue(rate.passing)

    def test_claude_behavior_recordings_include_child_calls_and_last_response(self):
        examples = [
            ("subagent", {"order": {"first": "Bash:-m unittest", "before": "Edit"}},
             "^Fixed", True, True),
            ("fork", {"tool_not_called": ["Read"]}, "db.py:25", False, True),
            ("plain-answer", {"tool_not_called": ["Edit"]}, "^Retries", True, True),
            ("command-denied", {"tool_not_called": ["Edit"]}, "^$", False, False),
        ]
        for name, assertion, pattern, passed, counted in examples:
            with self.subTest(recording=name):
                case = run_evals.BehaviorCase(
                    id=f"behavior/{name}", prompt="p", allowed_tools=(), timeout=60,
                    stage=False, fixture=None,
                    asserts=(assertion, {"final_text": {"match": [pattern]}}))
                verdict = self.judge(case, read_recording(name, route_window=None))
                self.assertEqual((verdict.passed, verdict.counted), (passed, counted))

    def test_expected_skill_passes(self):
        self.assertTrue(self.judge(self.routing("why"), run_result(routes=("why",))).passed)

    def test_extra_loads_alongside_the_target_still_pass(self):
        result = run_result(routes=("coding-guardrails", "backend-patterns"))
        self.assertTrue(self.judge(self.routing("backend-patterns"), result).passed)

    def test_any_of_member_passes(self):
        case = self.routing("code-reviewer", "code-review-checklist")
        self.assertTrue(self.judge(case, run_result(routes=("code-review-checklist",))).passed)

    def test_wrong_route_fails(self):
        self.assertFalse(self.judge(self.routing("why"), run_result(routes=("Explore",))).passed)

    def test_no_route_fails_a_case_that_expects_one(self):
        self.assertFalse(self.judge(self.routing("why"), run_result()).passed)

    def test_expect_none_passes_only_on_an_empty_route(self):
        self.assertTrue(self.judge(self.routing(), run_result()).passed)
        self.assertFalse(self.judge(self.routing(), run_result(routes=("why",))).passed)

    def test_error_run_does_not_count(self):
        verdict = self.judge(self.routing("why"), run_result(routes=("why",), error_class="error"))
        self.assertFalse(verdict.counted)

    def test_timeout_counts_as_a_failure(self):
        verdict = self.judge(self.routing(), run_result(error_class="timeout"))
        self.assertTrue(verdict.counted)
        self.assertFalse(verdict.passed)
        self.assertIn("timeout", verdict.detail)

    def test_behavior_case_passes_when_every_assertion_does(self):
        case = run_evals.BehaviorCase(
            id="behavior/x", prompt="p", allowed_tools=(), timeout=60, stage=False,
            asserts=({"tool_not_called": ["Write"]}, {"final_text": {"match": ["ok"]}}),
            fixture=None)
        self.assertTrue(self.judge(case, run_result(final_text="ok")).passed)
        verdict = self.judge(case, run_result(call("Write", file_path="x")))
        self.assertFalse(verdict.passed)
        self.assertIn("Write", verdict.detail)


def claude_plan(cases):
    return run_evals.Plan(run_evals.ClaudeHarness(), h.Options(), cases, [], {}, {})


class RunOneTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("shutil.which", return_value="/bin/claude"))

    def test_a_run_that_raises_is_an_error_outcome_not_an_abort(self):
        # An empty before/ makes the fixture's `git commit` fail before claude
        # starts; the run must come back as an uncounted error naming the cause.
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp) / "fixture"
            (fixture / "before").mkdir(parents=True)
            case = run_evals.BehaviorCase(
                id="behavior/x", prompt="p", allowed_tools=(), timeout=60, stage=False,
                asserts=({"tool_not_called": ["Write"]},), fixture=fixture)
            side = run_evals.Side("head", ROOT)
            outcome = run_evals.run_one(case, side, claude_plan([case]), n=1)
        self.assertEqual((outcome.case_id, outcome.side), ("behavior/x", "head"))
        self.assertFalse(outcome.verdict.counted)
        self.assertIn("CalledProcessError", outcome.verdict.detail)
        self.assertEqual(run_evals.Rate.of([outcome.verdict]).errors, 1)
        self.assertEqual(outcome.n, 1)
        self.assertIsNone(outcome.evidence)

    def run_routing(self, result) -> object:
        case = run_evals.RoutingCase(id="routing/why", prompt="p", targets=frozenset({"why"}))
        side = run_evals.Side("base", ROOT)
        with patch.object(run_evals, "run_process", return_value=result):
            return run_evals.run_one(case, side, claude_plan([case]), n=4)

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
        case = run_evals.BehaviorCase(
            id="behavior/x", prompt="/code-review", allowed_tools=(), timeout=60,
            stage=False, asserts=({"tool_not_called": ["Write"]},), fixture=None)
        side = run_evals.Side("head", ROOT)
        result = run_result(call("Agent", subagent_type="code-reviewer"),
                            call("Bash", parent="toolu_1", command="git diff"),
                            final_text="review")
        with patch.object(run_evals, "prepare_fixture"), \
                patch.object(run_evals, "run_process", return_value=result):
            outcome = run_evals.run_one(case, side, claude_plan([case]), n=2)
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

        case = run_evals.RoutingCase(id="routing/code-reviewer", prompt="review my changes",
                                     targets=frozenset({"code-reviewer"}), fixture=fixture)
        side = run_evals.Side("head", ROOT)
        with patch.object(run_evals, "run_process", side_effect=fake_run_claude):
            outcome = run_evals.run_one(case, side, claude_plan([case]), n=1)
        self.assertTrue(outcome.verdict.passed, outcome.verdict.detail)
        return seen

    def test_routing_run_without_a_fixture_starts_in_an_empty_directory(self):
        seen = self.routing_scratch(None)
        self.assertEqual(seen, {"window": run_evals.ROUTE_WINDOW, "files": []})

    def test_routing_run_with_a_fixture_starts_in_its_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp)
            for path, body in {"before/db.py": "one\n", "after/db.py": "two\n"}.items():
                (fixture / path).parent.mkdir(parents=True, exist_ok=True)
                (fixture / path).write_text(body)
            seen = self.routing_scratch(fixture)
        self.assertEqual(seen, {"window": run_evals.ROUTE_WINDOW, "files": [".git", "db.py"],
                                "status": [" M db.py"], "commits": "1"})


class StatusTest(unittest.TestCase):
    def rate(self, passes: int, counted: int, errors: int = 0):
        return run_evals.Rate(passes=passes, counted=counted, errors=errors)

    def test_regression_when_base_passes_and_head_fails(self):
        self.assertEqual(run_evals.status(self.rate(3, 3), self.rate(1, 3)), "REGRESSION")

    def test_fixed_when_base_fails_and_head_passes(self):
        self.assertEqual(run_evals.status(self.rate(0, 3), self.rate(2, 3)), "FIXED")

    def test_pass_and_fail_when_both_sides_agree(self):
        self.assertEqual(run_evals.status(self.rate(2, 3), self.rate(3, 3)), "PASS")
        self.assertEqual(run_evals.status(self.rate(1, 3), self.rate(0, 3)), "FAIL")

    def test_two_thirds_is_the_pass_line(self):
        self.assertEqual(run_evals.status(self.rate(4, 5), self.rate(3, 5)), "REGRESSION")
        self.assertEqual(run_evals.status(self.rate(2, 2, 1), self.rate(2, 3)), "PASS")

    def test_fewer_than_two_counted_runs_is_inconclusive_never_regression(self):
        self.assertEqual(run_evals.status(self.rate(3, 3), self.rate(0, 1, 2)), "INCONCLUSIVE")
        self.assertEqual(run_evals.status(self.rate(0, 0, 3), self.rate(3, 3)), "INCONCLUSIVE")

    def test_rate_excludes_errors_and_counts_timeouts_as_failures(self):
        verdicts = [run_evals.Verdict(True, True, ""), run_evals.Verdict(False, True, "timeout"),
                    run_evals.Verdict(False, False, "error")]
        self.assertEqual(run_evals.Rate.of(verdicts), self.rate(1, 2, 1))

    def test_gap_p_value_is_fishers_exact_test_two_sided(self):
        # Published worked examples: the tea tasting (3/4 vs 1/4) and the
        # dieting table (1/12 vs 9/12).
        self.assertAlmostEqual(run_evals.gap_p_value(self.rate(3, 4), self.rate(1, 4)), 34 / 70)
        self.assertAlmostEqual(run_evals.gap_p_value(self.rate(1, 12), self.rate(9, 12)),
                               0.002759, places=6)
        self.assertEqual(run_evals.gap_p_value(self.rate(5, 5), self.rate(5, 5)), 1.0)
        self.assertEqual(run_evals.gap_p_value(self.rate(0, 5), self.rate(0, 5)), 1.0)

    def test_confirmed_gap_must_be_wider_than_noise(self):
        # Splits identical configs produced in practice are UNSTABLE either way round.
        for low, high in ((self.rate(9, 15), self.rate(14, 15)),
                          (self.rate(6, 10), self.rate(9, 10)),
                          (self.rate(3, 8), self.rate(8, 8))):
            self.assertEqual(run_evals.confirmed_status(low, high), "UNSTABLE")
            self.assertEqual(run_evals.confirmed_status(high, low), "UNSTABLE")
        self.assertEqual(run_evals.confirmed_status(self.rate(13, 13), self.rate(6, 13)),
                         "REGRESSION")
        self.assertEqual(run_evals.confirmed_status(self.rate(6, 13), self.rate(13, 13)), "FIXED")

    def test_a_confirmed_case_on_one_side_of_the_line_keeps_its_plain_status(self):
        self.assertEqual(run_evals.confirmed_status(self.rate(13, 13), self.rate(9, 13)), "PASS")
        self.assertEqual(run_evals.confirmed_status(self.rate(8, 13), self.rate(0, 13)), "FAIL")
        self.assertEqual(run_evals.confirmed_status(self.rate(13, 13), self.rate(0, 1, 12)),
                         "INCONCLUSIVE")

    def test_exit_code_is_one_only_with_a_regression(self):
        self.assertEqual(
            run_evals.exit_code(["PASS", "FIXED", "UNSTABLE", "INCONCLUSIVE", "FAIL"]), 0)
        self.assertEqual(run_evals.exit_code(["PASS", "REGRESSION"]), 1)


check_eval_report = load_script("check-eval-report.py")


class CombinedTest(unittest.TestCase):
    def test_runtime_evidence_loss_overrides_rates_and_regressions(self):
        case = FindingsTest.PASSING
        outcomes = [FindingsTest().outcome(case, side, n, side == "base")
                    for side in ("base", "head") for n in (1, 2)]
        outcomes.append(eval_results.Outcome(case.id, "head",
                        h.UnsupportedAssertion("cannot observe").verdict(), (), "", 3))
        [row] = run_evals.rows_of([case], outcomes)
        self.assertEqual(row.status, "UNSUPPORTED")
        self.assertEqual(row.head.errors, 0)
        self.assertEqual(run_evals.exit_code(["REGRESSION", row.status]), 2)

    def test_compare_heads_only_after_coverage_and_uncertainty(self):
        rate = run_evals.Rate
        good, bad, few = rate(3, 3, 0), rate(0, 3, 0), rate(1, 1, 0)
        rows = [run_evals.Row(str(i), rate, rate)
                for i, rate in enumerate([good, bad, good, bad, few, few])]
        other = [run_evals.Row(str(i), rate, rate)
                 for i, rate in enumerate([good, bad, bad, good, good])]
        other.append(run_evals.Row("6", bad, good, initial="FIXED"))
        rows.append(run_evals.Row("6", good, good))
        results = {"codex": (other, []), "claude": (rows, [])}
        self.assertEqual(run_evals.comparisons(results, {}), {
            "0": "ALIGNED", "1": "SHARED GAP", "2": "CODEX GAP", "3": "CLAUDE GAP",
            "4": "UNCERTAIN", "5": "NOT COMPARABLE", "6": "UNCERTAIN"})
        self.assertEqual(run_evals.comparisons({"codex": (other, [])}, {}), {})

    def sample(self, full=True):
        case = FindingsTest.PASSING
        plans = {"claude": claude_plan([case]),
                 "codex": run_evals.Plan(run_evals.CodexHarness(),
                     h.Options("gpt-example", "high", {"CODEX_API_KEY": "codex-placeholder"}),
                     [case], [], {"routing/none": "partial visibility"},
                     {"behavior/agent": "Claude only"}, "1.2.3")}
        results = {}
        for name, plan in plans.items():
            result = h.RunResult((), (), "reply", "done", 0, "none", (), "",
                actions=(h.Action("shell", "echo codex-placeholder", 1, "command"),),
                isolation_warnings=("warning codex-placeholder",))
            outcomes = [eval_results.Outcome(case.id, side, h.Verdict(name == "claude", True, "route"),
                        (), "", n, result=result)
                        for side in ("base", "head") for n in (1, 2)]
            results[name] = run_evals.rows_of(plan.cases, outcomes), outcomes
        return run_evals.Report(run_evals.Setup("0" * 40, plans, []), results, "main",
                                "1" * 40, True, 2, full)

    def test_combined_report_has_one_marker_and_explains_missing_coverage(self):
        report = run_evals.render_report(self.sample(False))
        self.assertEqual(report.count("<!-- evals:"), 1)
        marker = json.loads(report.split("<!-- evals: ")[1].removesuffix(" -->\n"))
        self.assertEqual(marker, {"version": 2, "base": "0" * 40, "head": "1" * 40,
            "dirty": True, "runs": 2, "full": False,
            "harnesses": {"claude": "default", "codex": "gpt-example"}})
        for text in ("1.2.3", "high", "1 UNSUPPORTED", "1 N/A", "partial visibility",
                     "Claude only", "warning <REDACTED>", "NOT COMPARABLE"):
            self.assertIn(text, report)
        self.assertLess(report.index("CODEX GAP"), report.index("<details>"))
        self.assertNotIn("codex-placeholder", report)

    def test_findings_include_normalized_evidence_and_omit_secrets(self):
        data = self.sample()
        found = run_evals.findings_of(data)
        self.assertEqual(found["version"], 2)
        self.assertEqual(found["cases"], [])
        self.assertEqual(found["comparisons"]["routing/why"], "CODEX GAP")
        codex = found["harnesses"]["codex"]
        self.assertEqual(codex["excluded"], {"behavior/agent": "Claude only"})
        self.assertEqual(codex["unsupported"], {"routing/none": "partial visibility"})
        [case] = codex["cases"]
        self.assertEqual(case["permissions"], "read-only")
        self.assertEqual(case["runs"][0]["actions"][0]["subject"], "echo <REDACTED>")
        self.assertNotIn("codex-placeholder", json.dumps(found))
        del data.results["claude"]
        del data.setup.plans["claude"]
        single = run_evals.findings_of(data)
        self.assertEqual(list(single["harnesses"]), ["codex"])
        self.assertNotIn("cases", single)
        self.assertNotIn("comparisons", single)

    def test_native_output_never_enters_findings_or_legacy_calls(self):
        report = self.sample()
        rows, outcomes = report.results["codex"]
        native = {"command": "pwd", "aggregated_output": "private-output"}
        result = h.RunResult((h.ToolCall("command_execution", native, None),),
                             (), "reply", "result", 0, "none", (), "",
                             actions=(h.Action("shell", "pwd", 1, "command_execution", native),))
        evidence = eval_results.RunEvidence.of(result, subagents=True)
        outcomes[0] = run_evals.replace(outcomes[0], result=result, evidence=evidence)
        findings = json.dumps(run_evals.findings_of(report))
        self.assertIn("pwd", findings)
        self.assertNotIn("private-output", findings)

    def test_missing_route_with_opaque_reads_is_not_a_failure(self):
        case = FindingsTest.PASSING
        result = h.RunResult((), (), "", "result", 0, "none", (), "",
                             capabilities=h.Capabilities(actions=frozenset({"shell"})))
        self.assertTrue(run_evals.judge(case, result, ROOT, {}).unsupported)

    def test_full_inventory_with_confirmation_fits_a_pr_body(self):
        from eval_coverage import validate_coverage

        cases = {name: run_evals.load_cases(ROOT, name) for name in eval_results.HARNESSES}
        limits = validate_coverage(ROOT, cases)
        plans, results = {}, {}
        for name, adapter in (("claude", run_evals.ClaudeHarness()), ("codex", run_evals.CodexHarness())):
            applicable = {c.id for c in cases[name]}
            runnable = [c for c in cases[name] if c.id not in limits[name]]
            plans[name] = run_evals.Plan(adapter, h.Options(), runnable, [],
                {k: v for k, v in limits[name].items() if k in applicable},
                {k: v for k, v in limits[name].items() if k not in applicable})
            results[name] = ([run_evals.Row(c.id, run_evals.Rate(8, 13, 0),
                              run_evals.Rate(12, 13, 0), "FIXED") for c in runnable], [])
        data = run_evals.Report(run_evals.Setup("0" * 40, plans, []), results, "main",
                                "1" * 40, False, 3, True)
        report = run_evals.render_report(data)
        self.assertLess(len(report.encode()), 60000)
        self.assertEqual(report.count("<details>"), 4)
        self.assertIn('"full":true', report)

    def test_runtime_loss_marks_selection_partial_and_distinct_from_errors(self):
        data = self.sample()
        rows, outcomes = data.results["codex"]
        outcomes.extend([
            eval_results.Outcome("routing/why", "head", h.UnsupportedAssertion("opaque").verdict(),
                              (), "", 3),
            eval_results.Outcome("routing/why", "base", h.Verdict(False, False, "rate limit"),
                              (), "", 3),
        ])
        rows[:] = run_evals.rows_of(data.setup.plans["codex"].cases, outcomes)
        report = run_evals.render_report(data)
        self.assertIn("1 infrastructure error", report)
        self.assertIn("rate limit", report)
        self.assertIn('"full":false', report)
        self.assertIn("opaque", report)
        self.assertNotIn("CODEX GAP", report)
        self.assertNotIn("0/2 | UNSUPPORTED", report)
        found = run_evals.findings_of(data)
        self.assertEqual(found["comparisons"]["routing/why"], "NOT COMPARABLE")
        self.assertFalse(found["full"])

    def test_confirmed_fix_retains_combined_rates_and_p_value_outside_triage(self):
        data = self.sample()
        rows, _ = data.results["claude"]
        rows[0] = run_evals.Row("routing/why", run_evals.Rate(2, 13, 0),
                                run_evals.Rate(13, 13, 0), "FIXED")
        found = run_evals.findings_of(data)
        self.assertEqual(found["cases"], [])
        [case] = found["harnesses"]["claude"]["cases"]
        self.assertEqual((case["base"], case["head"], case["status"]), ("2/13", "13/13", "FIXED"))
        self.assertAlmostEqual(case["confirmation"]["p_value"], 0.000020, places=6)
        self.assertEqual(found["comparisons"]["routing/why"], "CODEX GAP")


class ReportTest(unittest.TestCase):
    def render(self, rows, plugins=()):
        setup = run_evals.Setup(FindingsTest.BASE_SHA, {"claude": claude_plan([])}, [])
        outcomes = [eval_results.Outcome("routing/why", "head", h.Verdict(True, True, "ok"),
                                     plugins, "claude-sonnet-5-5")]
        return run_evals.render_report(run_evals.Report(
            setup, {"claude": (rows, outcomes)}, "main", FindingsTest.HEAD_SHA, True, 3, True))

    def rows(self):
        r = run_evals.Rate
        return [
            run_evals.Row("routing/why", r(3, 3, 0), r(0, 3, 0)),
            run_evals.Row("routing/none-1", r(3, 3, 0), r(3, 3, 0)),
            run_evals.Row("behavior/spec-asks-first", r(1, 1, 2), r(3, 3, 0)),
        ]

    def test_single_harness_marker_names_only_that_harness(self):
        report = self.render(self.rows())
        self.assertNotIn("Head comparison", report)
        marker = json.loads(report.split("<!-- evals: ")[1].removesuffix(" -->\n"))
        self.assertEqual(marker["harnesses"], {"claude": "claude-sonnet-5-5"})
        self.assertTrue(marker["full"])

    def test_report_lists_notable_cases_and_one_table_per_tier(self):
        report = self.render(self.rows())
        self.assertIn("1 REGRESSION", report)
        self.assertIn("- REGRESSION `routing/why`", report)
        self.assertIn("- INCONCLUSIVE `behavior/spec-asks-first`", report)
        self.assertIn("| `routing/why` | 3/3 | 0/3 | REGRESSION |", report)
        self.assertIn("| `behavior/spec-asks-first` | 1/1, 2 err | 3/3 | INCONCLUSIVE |", report)
        self.assertLess(report.index("claude Routing"), report.index("claude Behavior"))

    def test_isolation_warning_names_the_plugins(self):
        report = self.render(self.rows(), plugins=("cc-plugin-telemetry",))
        self.assertIn("cc-plugin-telemetry", report)
        self.assertIn("isolation", report.lower())
        self.assertNotIn("isolation", self.render(self.rows()).lower())


class ConfirmationTest(unittest.TestCase):
    """The main pass, then 10 more runs per side for each REGRESSION or FIXED
    case. run_one is stubbed: each (case, side) replays a script of passes."""

    SIDES = run_evals.Sides(
        base=run_evals.Side("base", ROOT),
        head=run_evals.Side("head", ROOT),
    )

    def evaluate(self, scripts: dict[str, tuple[str, str]], on_run=None) -> dict:
        """scripts maps a case id to (base, head) strings of p and f, one per run."""
        cases = [run_evals.RoutingCase(id=i, prompt="p", targets=frozenset({"why"}))
                 for i in scripts]
        self.calls: dict[tuple[str, str], int] = {}
        lock = threading.Lock()

        def fake_run_one(case, side, plan, n):
            with lock:
                self.calls[(case.id, side.name)] = self.calls.get((case.id, side.name), 0) + 1
            if on_run:
                on_run(case, side, n)
            script = scripts[case.id][side.name == "head"]
            verdict = run_evals.Verdict(script[n - 1] == "p", True, "stub")
            return eval_results.Outcome(case.id, side.name, verdict, (), "claude-sonnet-5-5", n)

        with patch.object(run_evals, "run_one", side_effect=fake_run_one), \
                contextlib.redirect_stderr(io.StringIO()) as self.progress:
            rows, self.outcomes = run_evals.evaluate(
                {"claude": claude_plan(cases)}, self.SIDES, runs=3, jobs=1)["claude"]
        return {r.case_id: r for r in rows}

    def test_only_the_harness_with_a_regression_gets_confirmation_runs(self):
        cases = [h.RoutingCase("routing/why", "p", frozenset({"why"}))]
        plans = {"claude": claude_plan(cases),
                 "codex": run_evals.Plan(run_evals.CodexHarness(), h.Options(), cases, [], {}, {})}

        def fake_run_one(case, side, plan, n):
            passed = plan.harness.name == "claude" or side.name == "base"
            return eval_results.Outcome(case.id, side.name, h.Verdict(passed, True, "stub"), (), "", n)

        with patch.object(run_evals, "run_one", side_effect=fake_run_one), \
                contextlib.redirect_stderr(io.StringIO()):
            results = run_evals.evaluate(plans, self.SIDES, runs=3, jobs=2)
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
        self.assertEqual(run_evals.exit_code(r.status for r in rows.values()), 1)
        # Confirmation runs are numbered on from the main pass's.
        self.assertIn("head routing/fixed #13:", self.progress.getvalue())
        self.assertNotIn("#14:", self.progress.getvalue())

    def test_a_flagged_case_is_rescored_on_all_its_runs_and_may_flip_back(self):
        # base 3/3 then 5/10 is 8/13, under two thirds; head 1/3 then 3/10 is 4/13.
        row = self.evaluate({"routing/noisy": ("ppp" + "pfpfpfpfpf", "fpf" + "pffpffpfff")})[
            "routing/noisy"]
        self.assertEqual((str(row.base), str(row.head)), ("8/13", "4/13"))
        self.assertEqual((row.status, row.initial, row.rechecked), ("FAIL", "REGRESSION", True))
        self.assertEqual(run_evals.exit_code([row.status]), 0)

    def test_a_flagged_case_still_across_the_line_by_a_noisy_gap_is_unstable(self):
        # base 12/13 passes and head 8/13 fails, but p is 0.16.
        row = self.evaluate({"routing/noisy": ("ppp" + "p" * 9 + "f", "fpf" + "pppppppfff")})[
            "routing/noisy"]
        self.assertEqual((str(row.base), str(row.head)), ("12/13", "8/13"))
        self.assertEqual((row.status, row.initial), ("UNSTABLE", "REGRESSION"))
        self.assertEqual(run_evals.exit_code([row.status]), 0)

    def test_stop_signal_during_confirmation_unwinds_like_the_main_pass(self):
        saved = {s: signal.getsignal(s) for s in run_evals.STOP_SIGNALS}
        self.addCleanup(lambda: [signal.signal(s, h) for s, h in saved.items()])
        self.addCleanup(run_evals._stopping.clear)
        run_evals.install_stop_handlers()

        def stop_at_the_first_confirmation_run(case, side, n):
            if n == 4 and side.name == "base":
                os.kill(os.getpid(), signal.SIGTERM)
                # Block until the handler has run, however the OS delivers it.
                self.assertTrue(run_evals._stopping.wait(5))

        with self.assertRaises(KeyboardInterrupt):
            self.evaluate({"routing/regression": ("ppp" + "p" * 10, "fff" + "f" * 10)},
                          on_run=stop_at_the_first_confirmation_run)
        self.assertTrue(run_evals._stopping.is_set())
        # The queued confirmation runs were canceled while the first slept.
        self.assertEqual(self.calls, {("routing/regression", "base"): 4,
                                      ("routing/regression", "head"): 3})

    def test_report_shows_combined_rates_and_marks_confirmed_cases(self):
        r = run_evals.Rate
        rows = [
            run_evals.Row("routing/why", r(13, 13, 0), r(2, 13, 0), initial="REGRESSION"),
            run_evals.Row("routing/noisy", r(8, 13, 0), r(4, 13, 0), initial="REGRESSION"),
            run_evals.Row("routing/unstable", r(8, 13, 0), r(12, 13, 0), initial="FIXED"),
            run_evals.Row("routing/none-1", r(3, 3, 0), r(3, 3, 0)),
        ]
        report = ReportTest().render(rows)
        self.assertIn("3 flagged cases re-run 10 more times per side", report)
        self.assertIn("- REGRESSION `routing/why`: base 13/13; head 2/13 "
                      "(p=2e-05; confirmed by 10 more runs per side)", report)
        self.assertIn("- FAIL `routing/noisy`: base 8/13; head 4/13 "
                      "(first scored REGRESSION; 10 more runs per side did not confirm it)", report)
        self.assertIn("- UNSTABLE `routing/unstable`: base 8/13; head 12/13 "
                      "(first scored FIXED; p=0.16 after 10 more runs per side, "
                      "a gap noise can produce)", report)
        self.assertIn("1 REGRESSION · 0 FIXED · 1 UNSTABLE", report)
        self.assertIn("| `routing/why` | 13/13 | 2/13 | REGRESSION |", report)
        self.assertIn("| `routing/noisy` | 8/13 | 4/13 | FAIL |", report)
        self.assertNotIn("routing/none-1`:", report)


class FindingsTest(unittest.TestCase):
    """findings_of: the non-PASS cases and every run behind each, as JSON-ready data."""

    BASE_SHA = "0123456789abcdef0123456789abcdef01234567"
    HEAD_SHA = "fedcba9876543210fedcba9876543210fedcba98"

    ROUTING = run_evals.RoutingCase(id="routing/doc-templates-1", prompt="write a readme",
                                    targets=frozenset({"unslop", "doc-templates"}))
    BEHAVIOR = run_evals.BehaviorCase(
        id="behavior/spec-asks-first", prompt="spec it", allowed_tools=(), timeout=60,
        stage=False, asserts=({"tool_not_called": ["Write"]},), fixture=None)
    PASSING = run_evals.RoutingCase(id="routing/why", prompt="why is this here",
                                    targets=frozenset({"why"}))

    def outcome(self, case, side, n, passed, *, counted=True, plugins=()):
        verdict = run_evals.Verdict(passed, counted, "ok" if passed else f"fail {side} {n}")
        evidence = eval_results.RunEvidence(routes=("unslop",), calls=("Read: a.md",),
                                            final_text=f"{side} {n}") if counted else None
        return eval_results.Outcome(case.id, side, verdict, plugins, "claude-sonnet-5-5", n, evidence)

    def findings(self, cases, outcomes):
        plan = claude_plan(cases)
        setup = run_evals.Setup(self.BASE_SHA, {"claude": plan}, [])
        results = {"claude": (run_evals.rows_of(cases, outcomes), outcomes)}
        return run_evals.findings_of(run_evals.Report(
            setup, results, "main", self.HEAD_SHA, True, 3, True))

    def test_header_names_both_sides_the_model_and_the_plugins(self):
        found = self.findings([self.PASSING], [
            self.outcome(self.PASSING, s, n, True, plugins=("cc-plugin-telemetry",))
            for s in ("base", "head") for n in (1, 2, 3)])
        legacy = {k: found[k] for k in ("base", "head", "model", "runs", "plugins", "cases")}
        self.assertEqual(legacy, {
            "base": {"ref": "main", "sha": self.BASE_SHA},
            "head": {"sha": self.HEAD_SHA, "dirty": True},
            "model": "claude-sonnet-5-5", "runs": 3, "plugins": ["cc-plugin-telemetry"],
            "cases": [],
        })

    def test_only_non_pass_cases_appear(self):
        cases = [self.PASSING, self.ROUTING]
        outcomes = [self.outcome(c, s, n, c is self.PASSING)
                    for c in cases for s in ("base", "head") for n in (1, 2, 3)]
        found = self.findings(cases, outcomes)
        self.assertEqual([(c["id"], c["status"], c["base"], c["head"]) for c in found["cases"]],
                         [("routing/doc-templates-1", "FAIL", "0/3", "0/3")])

    def test_fixed_cases_are_left_out_since_head_already_passes(self):
        outcomes = [self.outcome(self.ROUTING, s, n, s == "head")
                    for s in ("base", "head") for n in (1, 2, 3)]
        self.assertEqual(self.findings([self.ROUTING], outcomes)["cases"], [])

    def test_a_case_lists_every_run_on_both_sides_base_first_then_by_number(self):
        # Shuffled the way the pool completes them; 5 is a confirmation run.
        outcomes = [self.outcome(self.ROUTING, "head", 5, False),
                    self.outcome(self.ROUTING, "base", 2, True),
                    self.outcome(self.ROUTING, "head", 1, False),
                    self.outcome(self.ROUTING, "base", 1, True, plugins=("cc-plugin-telemetry",)),
                    self.outcome(self.ROUTING, "base", 5, True),
                    self.outcome(self.ROUTING, "head", 2, False, counted=False)]
        runs = self.findings([self.ROUTING], outcomes)["cases"][0]["runs"]
        self.assertEqual([(r["side"], r["n"]) for r in runs],
                         [("base", 1), ("base", 2), ("base", 5),
                          ("head", 1), ("head", 2), ("head", 5)])
        self.assertEqual(runs[0], {
            "side": "base", "n": 1, "passed": True, "counted": True, "detail": "ok",
            "plugins": ["cc-plugin-telemetry"],
            "evidence": {"routes": ["unslop"], "calls": ["Read: a.md"], "final_text": "base 1"},
        })
        self.assertEqual(runs[4], {
            "side": "head", "n": 2, "passed": False, "counted": False, "detail": "fail head 2",
            "plugins": [], "evidence": None,
        })

    def test_routing_case_carries_sorted_targets_and_the_routing_file(self):
        outcomes = [self.outcome(self.ROUTING, s, n, False)
                    for s in ("base", "head") for n in (1, 2, 3)]
        case = self.findings([self.ROUTING], outcomes)["cases"][0]
        self.assertEqual({k: v for k, v in case.items() if k != "runs"}, {
            "id": "routing/doc-templates-1", "tier": "routing", "status": "FAIL",
            "base": "0/3", "head": "0/3", "prompt": "write a readme",
            "targets": ["doc-templates", "unslop"], "asserts": None,
            "case_file": "evals/routing.yaml",
        })

    def test_behavior_case_carries_its_asserts_and_its_case_file(self):
        outcomes = [self.outcome(self.BEHAVIOR, s, n, s == "base")
                    for s in ("base", "head") for n in (1, 2, 3)]
        case = self.findings([self.BEHAVIOR], outcomes)["cases"][0]
        self.assertEqual({k: v for k, v in case.items() if k != "runs"}, {
            "id": "behavior/spec-asks-first", "tier": "behavior", "status": "REGRESSION",
            "base": "3/3", "head": "0/3", "prompt": "spec it",
            "targets": None, "asserts": [{"tool_not_called": ["Write"]}],
            "case_file": "evals/behavior/spec-asks-first/case.yaml",
        })


class RunOutputsTest(unittest.TestCase):
    """run() over the real cases, with preflight, the sides, and the model runs stubbed."""

    def run_evals(self, tmp: Path, passed: bool, findings: Path | None) -> str:
        def fake_evaluate(plans, sides, runs, jobs):
            cases = plans["claude"].cases
            verdict = run_evals.Verdict(passed, True, "stub")
            outcomes = [eval_results.Outcome(c.id, s, verdict, (), "claude-sonnet-5-5", n,
                                          eval_results.RunEvidence((), (), "reply"))
                        for c in cases for s in ("base", "head") for n in range(1, runs + 1)]
            return {"claude": (run_evals.rows_of(cases, outcomes), outcomes)}

        out = tmp / f"report-{findings is not None}.md"
        args = argparse.Namespace(dry_run=False, only=None, base="main", env_file=None, runs=2, jobs=1,
                                  model=None, out=str(out),
                                  findings=str(findings) if findings else None)
        setup = run_evals.Setup("0" * 40, {"claude": claude_plan(run_evals.load_cases(ROOT))}, [])
        with patch.object(run_evals, "preflight", return_value=setup), \
                patch.object(run_evals, "eval_sides", return_value=contextlib.nullcontext()), \
                patch.object(run_evals, "evaluate", side_effect=fake_evaluate), \
                contextlib.redirect_stderr(io.StringIO()) as self.stderr:
            run_evals.run(args)
        return out.read_text()

    def test_findings_file_is_valid_json_and_the_report_is_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            plain = self.run_evals(tmp, passed=False, findings=None)
            with_findings = self.run_evals(tmp, passed=False, findings=tmp / "findings.json")
            found = json.loads((tmp / "findings.json").read_text())
        self.assertEqual(with_findings, plain)
        self.assertIn(f"findings written to {tmp / 'findings.json'}", self.stderr.getvalue())
        self.assertEqual(found["runs"], 2)
        self.assertTrue(found["cases"])
        self.assertTrue(all(c["status"] == "FAIL" for c in found["cases"]))
        self.assertEqual(len(found["cases"][0]["runs"]), 4)

    def test_findings_and_report_are_written_into_missing_directories(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            findings = tmp / "triage" / "findings.json"
            self.run_evals(tmp, passed=False, findings=findings)
            self.assertTrue(json.loads(findings.read_text())["cases"])

    def test_findings_file_has_no_cases_when_every_case_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            self.run_evals(tmp, passed=True, findings=tmp / "findings.json")
            found = json.loads((tmp / "findings.json").read_text())
        self.assertEqual(found["cases"], [])


class CheckEvalReportTest(unittest.TestCase):
    def test_full_combined_runner_report_passes(self):
        body = run_evals.render_report(CombinedTest().sample())
        self.assertTrue(check_eval_report.has_report(body, {"claude", "codex"}))

    def test_one_report_must_cover_every_required_harness_in_full(self):
        single = ReportTest().render([])
        partial = run_evals.render_report(CombinedTest().sample(False))
        self.assertTrue(check_eval_report.has_report(single, {"claude"}))
        self.assertFalse(check_eval_report.has_report(single, {"claude", "codex"}))
        self.assertFalse(check_eval_report.has_report(single + partial, {"codex"}))

    def test_opt_out_with_a_reason_passes(self):
        for dash in ("—", "–", "-", "--"):
            with self.subTest(dash=dash):
                self.assertTrue(check_eval_report.has_report(f"Fix.\n\nevals: n/a {dash} typo only\n", {"claude"}))

    def test_opt_out_without_a_reason_fails(self):
        self.assertFalse(check_eval_report.has_report("evals: n/a --\r\n", {"claude"}))
        self.assertFalse(check_eval_report.has_report("evals: n/a —\n", {"claude"}))
        self.assertFalse(check_eval_report.has_report("evals: n/a\n", {"claude"}))
        # The reason must sit on the opt-out's own line.
        self.assertFalse(check_eval_report.has_report("evals: n/a —\n\n## Summary", {"claude"}))
        self.assertFalse(check_eval_report.has_report("evals: n/a\n- tightened wording", {"claude"}))

    def test_absent_report_fails(self):
        self.assertFalse(check_eval_report.has_report("", {"claude"}))
        self.assertFalse(check_eval_report.has_report("Tightened the why description.", {"claude"}))

    def test_malformed_marker_fails(self):
        self.assertFalse(check_eval_report.has_report("<!-- evals: base=main head=HEAD -->", {"claude"}))

    def test_incomplete_or_invalid_marker_fails(self):
        marker = CombinedTest().sample().marker()
        invalid = [None, [], *({k: v for k, v in marker.items() if k != key} for key in marker)]
        for key, value in (("version", 1), ("base", "main"), ("head", "HEAD"), ("dirty", 0),
                           ("runs", True), ("runs", 0), ("full", 1), ("harnesses", ["claude"]),
                           ("harnesses", {"claude": "  "}), ("harnesses", {"claude": 1})):
            invalid.append({**marker, key: value})
        for data in invalid:
            with self.subTest(data=data):
                body = f"<!-- evals: {json.dumps(data)} -->"
                self.assertFalse(check_eval_report.has_report(body, {"claude"}))

    def test_check_uses_only_pr_changes_even_when_base_and_checkout_differ(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_evals.prepare_fixture(None, root, stage=False)

            def commit(*paths):
                for path in paths:
                    (root / path).parent.mkdir(parents=True, exist_ok=True)
                    (root / path).touch()
                git_out(root, "add", ".")
                git_out(root, "-c", "commit.gpgsign=false", "commit", "-qm", "fixture")
                return git_out(root, "rev-parse", "HEAD").strip()

            def check(head, body=""):
                env = {**os.environ, "PR_BASE": base, "PR_HEAD": head, "PR_BODY": body}
                result = subprocess.run([sys.executable, str(SCRIPTS / "check-eval-report.py")],
                                        cwd=root, env=env, capture_output=True, text=True)
                return result.returncode

            common = commit("README.md")
            exempt = commit("skills/synced/a", "platforms/claude/settings.json.example",
                            "platforms/antigravity/a")
            claude = commit("scripts/eval_claude.py")
            shared = commit("evals/fixtures/a/before/file")
            git_out(root, "checkout", "-q", common)
            base = commit("scripts/eval_codex.py")

            self.assertEqual(check(exempt), 0)
            self.assertEqual(check(claude), 1)
            self.assertEqual(check(claude, ReportTest().render([])), 0)
            self.assertEqual(check(shared, ReportTest().render([])), 1)
            self.assertEqual(check(shared, run_evals.render_report(CombinedTest().sample())), 0)
            self.assertEqual(check(shared, "evals: n/a — typo only"), 0)
            self.assertNotEqual(check("--help"), 0)


# --- Characterization: frozen output of the original runner -----------------
#
# Each test below replays fixed evidence through the runner and compares the
# result with a golden file under evals/characterization/, frozen from the
# pre-extraction runner named in that directory's README. The goldens are the
# parity contract for the eval runner refactor: an extraction updates where
# these tests find a symbol or patch the process boundary, never the goldens.

CHARACTERIZATION = ROOT / "evals" / "characterization"
# Set only to freeze the goldens at the revision the README records.
UPDATE_CHARACTERIZATION = os.environ.get("UPDATE_CHARACTERIZATION") == "1"
# Synthetic credentials. Every report and findings file must omit them.
CLAUDE_SENTINEL = "characterization-claude-credential-7e1f"
CODEX_SENTINEL = "characterization-codex-credential-4b9d"
SENTINELS = (CLAUDE_SENTINEL, CODEX_SENTINEL)
FIXED_BASE_SHA = "b" * 40
FIXED_HEAD_SHA = "c" * 40


class Golden(unittest.TestCase):
    maxDiff = None

    def golden(self, name: str, actual: str) -> None:
        path = CHARACTERIZATION / name
        if UPDATE_CHARACTERIZATION:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(actual)
        self.assertEqual(actual, path.read_text(),
                         f"{name} differs from the original runner's output")

    def golden_json(self, name: str, data: object) -> None:
        self.golden(name, json.dumps(data, indent=2) + "\n")

    def assert_no_sentinel(self, *texts: str) -> None:
        for text in texts:
            for sentinel in SENTINELS:
                self.assertNotIn(sentinel, text)


def verdict_data(verdict) -> dict:
    return {"passed": verdict.passed, "counted": verdict.counted,
            "unsupported": verdict.unsupported, "detail": verdict.detail}


def rate_data(rate) -> dict:
    return {"passes": rate.passes, "counted": rate.counted, "errors": rate.errors,
            "text": str(rate), "passing": rate.passing}


def codex_replay(name: str, case):
    parser = run_evals.CodexHarness().parser(case)
    for line in (RECORDINGS / "codex" / f"{name}.jsonl").read_text().splitlines():
        if parser.feed(line):
            break
    return parser.finish(None, False)


def claude_result(line_list, *, exit_status=0, timed_out=False, route_window=3):
    parser = run_evals.ClaudeParser(route_window)
    for line in line_list:
        if parser.feed(line):
            break
    return parser.finish(exit_status, timed_out)


def claude_answer(text: str) -> str:
    return json.dumps({"type": "result", "is_error": False, "result": text})


class CharacterizeCLIOptionsTest(Golden):
    """Every public flag: its spelling, default, choices, and help."""

    def test_flags_defaults_and_help_match_the_original_runner(self):
        captured = []
        original = argparse.ArgumentParser.parse_args

        def capture(parser, *args, **kwargs):
            captured.append(parser)
            return original(parser, *args, **kwargs)

        with patch.object(argparse.ArgumentParser, "parse_args", autospec=True,
                          side_effect=capture):
            defaults = run_evals.parse_args([])
        [parser] = captured
        options = [{
            "flags": action.option_strings, "dest": action.dest,
            "default": str(action.default) if isinstance(action.default, Path) else action.default,
            "choices": list(action.choices) if action.choices else None,
            "type": getattr(action.type, "__name__", None), "metavar": action.metavar,
            "nargs": action.nargs, "required": action.required, "help": action.help,
        } for action in parser._actions]
        self.golden_json("cli-options.json", {
            "description": parser.description, "epilog": parser.epilog,
            "options": options, "defaults": vars(defaults),
        })
        for argv in (["--runs", "0"], ["--jobs", "-1"], ["--harness", "gemini"],
                     ["--codex-auth", "key"], ["--codex-effort", "max"]):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit) as stop:
                run_evals.parse_args(argv)
            self.assertEqual(stop.exception.code, 2)


class CharacterizeScoringTest(Golden):
    """Rates, statuses, Fisher p-values, confirmation decisions, and exits."""

    RATES = [(0, 0, 0), (0, 1, 2), (1, 1, 0), (2, 3, 0), (1, 3, 2), (3, 3, 0), (0, 3, 0),
             (2, 2, 1), (8, 13, 0), (12, 13, 0), (13, 13, 0), (2, 13, 0), (4, 13, 0), (0, 13, 0)]

    def test_status_p_value_and_confirmation_grid(self):
        Rate = run_evals.Rate
        grid = []
        for base in self.RATES:
            for head in self.RATES:
                a, b = Rate(*base), Rate(*head)
                grid.append({
                    "base": str(a), "head": str(b), "status": run_evals.status(a, b),
                    "confirmed_status": run_evals.confirmed_status(a, b),
                    "p_value": run_evals.gap_p_value(a, b),
                })
        rates = {str(Rate(*r)): rate_data(Rate(*r)) for r in self.RATES}
        verdicts = [h.Verdict(True, True, "pass"), h.Verdict(False, True, "fail"),
                    h.Verdict(False, True, "timeout"), h.Verdict(False, False, "error"),
                    h.UnsupportedAssertion("cannot observe").verdict()]
        rate_of = {"".join("PFTEU"[i] for i in chosen): rate_data(run_evals.Rate.of(
                       verdicts[i] for i in chosen))
                   for chosen in ((0, 0, 1), (0, 2, 3), (3, 3, 0), (4, 0, 0), (4, 4, 4), (0, 1, 2, 3, 4))}
        statuses = ("PASS", "FAIL", "FIXED", "REGRESSION", "UNSTABLE", "INCONCLUSIVE", "UNSUPPORTED")
        exits = {"+".join(combo) or "(none)": run_evals.exit_code(combo)
                 for combo in [(), *[(s,) for s in statuses], ("REGRESSION", "UNSUPPORTED"),
                               ("PASS", "REGRESSION"), ("FIXED", "UNSTABLE", "INCONCLUSIVE")]}
        self.golden_json("scoring.json", {
            "constants": {"confirm_statuses": list(run_evals.CONFIRM_STATUSES),
                          "confirm_runs": run_evals.CONFIRM_RUNS,
                          "confirm_alpha": run_evals.CONFIRM_ALPHA,
                          "routing_timeout": eval_results.ROUTING_TIMEOUT,
                          "behavior_timeout": eval_results.DEFAULT_BEHAVIOR_TIMEOUT,
                          "shell_timeout": eval_results.SHELL_ASSERT_TIMEOUT,
                          "report_version": run_evals.REPORT_VERSION,
                          "harnesses": list(eval_results.HARNESSES)},
            "rates": rates, "rate_of": rate_of, "grid": grid, "exit_codes": exits,
        })


class CharacterizeVerdictTest(Golden):
    """Recorded and synthetic evidence judged against every assertion type."""

    def behavior(self, *asserts, case_id="behavior/x"):
        return run_evals.BehaviorCase(id=case_id, prompt="p", allowed_tools=(), timeout=60,
                                      stage=False, asserts=asserts, fixture=None)

    def routing(self, *targets):
        return run_evals.RoutingCase(id="routing/x", prompt="p", targets=frozenset(targets))

    def test_verdicts_over_recordings_and_synthetic_evidence(self):
        claude_routing = ["route-skill", "route-read", "route-agent", "no-route", "window", "error"]
        claude_behavior = ["subagent", "fork", "plain-answer", "command-denied"]
        routing_cases = {"none": self.routing(), "why": self.routing("why"),
                         "security-analyst": self.routing("security-analyst"),
                         "docker-or-git": self.routing("docker-best-practices", "git-conventions"),
                         "alpha": self.routing("alpha"), "beta": self.routing("beta")}
        behavior_cases = {
            "order-native-positive": self.behavior({"order": {"first": "Bash:-m unittest", "before": "Edit"}}),
            "order-native-missing-first": self.behavior({"order": {"first": "Write", "before": "Read"}}),
            "order-native-wrong-order": self.behavior({"order": {"first": "Edit", "before": "Bash"}}),
            "order-action": self.behavior({"order": {"first": "file_read", "before": "file_edit"}}),
            "order-action-ambiguous": self.behavior(
                {"order": {"first": "file_edit:note", "before": "file_edit:copy"}}),
            "order-skill-load": self.behavior({"order": {"first": "skill_load:alpha",
                                                         "before": "final_response"}}),
            "action-called-read": self.behavior({"action_called": "file_read"}),
            "action-called-agent": self.behavior({"action_called": "agent_start:debugger"}),
            "action-not-called-edit": self.behavior({"action_not_called": ["file_edit", "shell:rm "]}),
            "tool-not-called-read": self.behavior({"tool_not_called": ["Read"]}),
            "tool-not-called-agent": self.behavior({"tool_not_called": ["Task"]}),
            "final-text": self.behavior({"final_text": {"match": ["(?i)fixed|retries|done"],
                                                        "not_match": ["TODO"]}}),
            "final-text-miss": self.behavior({"final_text": {"match": ["^Nothing like this$"]}}),
            "prose": self.behavior({"prose": {"source": "final_text"}}),
            "no-paths": self.behavior({"no_paths": ["*.orig"]}),
        }
        synthetic = {
            "claude-timeout": claude_result(
                [assistant_tool_use("Read", {"file_path": "a.py"}, None)],
                exit_status=-9, timed_out=True, route_window=None),
            "claude-nonzero-exit": claude_result([claude_answer("done")], exit_status=1,
                                                 route_window=None),
            "claude-skill-read": claude_result([
                assistant_tool_use("Read", {"file_path": "$CLAUDE_CONFIG_DIR/skills/why/SKILL.md"},
                                   None, "read"),
                tool_result("read"), claude_answer("done")]),
        }
        table = []

        def judge(source, name, case, result):
            with tempfile.TemporaryDirectory() as scratch:
                verdict = run_evals.judge(case, result, Path(scratch), {})
            table.append({"evidence": source, "case": name, **verdict_data(verdict)})

        for recording in claude_routing:
            result = read_recording(recording)
            for name, case in routing_cases.items():
                judge(f"claude/{recording}", name, case, result)
        for recording in claude_behavior:
            result = read_recording(recording, route_window=None)
            for name, case in behavior_cases.items():
                judge(f"claude/{recording}", name, case, result)
        for recording in ("routing", "no-route", "edit", "error"):
            for name, case in routing_cases.items():
                judge(f"codex/{recording}", name, case, codex_replay(recording, case))
            for name, case in behavior_cases.items():
                judge(f"codex/{recording}", name, case, codex_replay(recording, case))
        for source, result in synthetic.items():
            for name, case in {**routing_cases, **behavior_cases}.items():
                judge(source, name, case, result)
        self.golden_json("verdicts.json", table)
        outcomes = {(row["evidence"], row["case"]): row for row in table}
        # Independent anchors: an agent route passes, atomic edits cannot be
        # ordered, a timeout counts as a failure and an error does not count.
        self.assertTrue(outcomes[("claude/route-agent", "security-analyst")]["passed"])
        self.assertTrue(outcomes[("codex/edit", "order-action-ambiguous")]["unsupported"])
        self.assertEqual(outcomes[("claude-timeout", "prose")]["detail"], "timeout")
        self.assertFalse(outcomes[("claude/error", "why")]["counted"])
        self.assertTrue(outcomes[("codex/routing", "tool-not-called-read")]["unsupported"])


def write_suite(root: Path, side: str) -> None:
    """A minimal suite revision. The probe skill names its side."""
    for name in ("why", "probe", "docker-best-practices"):
        skill = root / "skills" / name / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(f"---\nname: {name}\ndescription: Characterization {name}.\n---\n"
                         + (f"side: {side}\n" if name == "probe" else ""))
    claude = root / "platforms/claude"
    claude.mkdir(parents=True)
    (claude / "CLAUDE.md").write_text("# Claude\n")
    (claude / "settings.json.example").write_text("{}")
    codex = root / "platforms/codex"
    (codex / "skills").mkdir(parents=True)
    (codex / "AGENTS.md").write_text("# Codex\n")
    for name in ("why", "probe"):
        (codex / "skills" / name).symlink_to(f"../../../skills/{name}")
    git_out(root, "init", "-q")


class Step:
    """One scripted run: a stream, its exit status, and whether it timed out,
    or an exception raised where the process would start."""

    def __init__(self, lines=(), *, recording=None, exit_status=0, timed_out=False, raises=None):
        self.lines, self.recording = list(lines), recording
        self.exit_status, self.timed_out, self.raises = exit_status, timed_out, raises

    def stream(self, skills: Path) -> list[str]:
        if self.recording:
            lines = (RECORDINGS / f"{self.recording}.jsonl").read_text().splitlines()
        else:
            lines = self.lines
        return [line.replace("{skills}", str(skills)) for line in lines]


class ReplayProcess:
    def __init__(self, lines, returncode):
        self.stdout = iter(lines)
        self.returncode = returncode


def codex_item(item_id, item_type, **fields) -> list[str]:
    item = {"id": item_id, "type": item_type}
    return [json.dumps({"type": "item.started", "item": {**item, "status": "in_progress"}}),
            json.dumps({"type": "item.completed", "item": {**item, **fields}})]


def codex_answer(text: str) -> list[str]:
    return [json.dumps({"type": "item.completed", "item": {
        "id": "answer", "type": "agent_message", "phase": "final_answer", "text": text}}),
        json.dumps({"type": "turn.completed"})]


def codex_skill_read(name: str) -> list[str]:
    path = "{skills}/" + name + "/SKILL.md"
    output = f"---\\nname: {name}\\n"
    return [*codex_item("read", "command_execution", command=f"cat {path}",
                        aggregated_output=output, exit_code=0, status="completed"),
            *codex_answer("Read it.")]


# Per harness and case: the case, then the steps each side plays, one letter
# per run. The first three runs are the main pass; the rest are confirmation.
def replay_scenario():
    sentinel_stream = [
        assistant_tool_use("Bash", {"command": f"echo {CLAUDE_SENTINEL}"}, None, "bash"),
        tool_result("bash"),
        claude_answer(f"token {CLAUDE_SENTINEL} handled"),
    ]
    reproduce_first = [
        assistant_tool_use("Bash", {"command": "python3 -m unittest"}, None, "test"),
        tool_result("test"),
        assistant_tool_use("Edit", {"file_path": "discount.py"}, "toolu_sub", "edit"),
        tool_result("edit"), claude_answer("Fixed. The boundary now counts."),
    ]
    edit_first = [
        assistant_tool_use("Edit", {"file_path": "discount.py"}, None, "edit"),
        tool_result("edit"),
        assistant_tool_use("Bash", {"command": "python3 -m unittest"}, None, "test"),
        tool_result("test"), claude_answer("Changed the discount."),
    ]
    window = [assistant_tool_use("Read", {"file_path": name}, None, name)
              for name in ("a.py", "b.py", "c.py")]
    window += [tool_result(name) for name in ("a.py", "b.py", "c.py")]
    why_read = [
        assistant_tool_use("Read", {"file_path": "$CLAUDE_CONFIG_DIR/skills/why/SKILL.md"},
                           None, "read"),
        tool_result("read"), claude_answer("Because."),
    ]
    behavior = lambda case_id, prompt, *asserts, **extra: h.BehaviorCase(
        id=case_id, prompt=prompt, allowed_tools=extra.get("allowed_tools", ()),
        timeout=60, stage=False, asserts=asserts, fixture=None)
    routing = lambda case_id, prompt, *targets: h.RoutingCase(case_id, prompt, frozenset(targets))
    claude = {
        "agent": (routing("routing/security-analyst", "audit the deps", "security-analyst"),
                  {"P": Step([assistant_tool_use("Agent", {"subagent_type": "security-analyst"},
                                                 None)], exit_status=-15),
                   "F": Step([claude_answer("Dependencies look current.")])},
                  "PPP" + "P" * 10, "FPF" + "PPPPPPPFFF"),
        "why": (routing("routing/why", "why is this here", "why"),
                {"P": Step(why_read), "F": Step(window, exit_status=-15)},
                "PPP" + "PFPFPFPFPF", "FPF" + "PFFPFFPFFF"),
        "none": (routing("routing/none-1", "what is a process"),
                 {"P": Step(recording="no-route"),
                  "F": Step([assistant_tool_use("Skill", {"skill": "why"}, None),
                             claude_answer("Because.")])},
                 "PPP", "PPF"),
        "order": (behavior("behavior/reproduce-first", "fix the discount bug",
                           {"order": {"first": "Bash:-m unittest", "before": "Edit"}},
                           {"final_text": {"match": ["^Fixed"]}}),
                  {"P": Step(reproduce_first), "F": Step(edit_first)},
                  "PPP" + "P" * 10, "FFF" + "F" * 10),
        "errors": (behavior("behavior/errors", "explain the retry change",
                            {"tool_not_called": ["Edit"]}, {"final_text": {"match": ["^Retries"]}}),
                   {"E": Step(recording="route-read"),
                    "T": Step(recording="plain-answer", exit_status=-9, timed_out=True),
                    "X": Step(raises=f"spawn failed with {CLAUDE_SENTINEL}"),
                    "C": Step(recording="command-denied"),
                    "P": Step(recording="plain-answer")},
                   "EET", "XCP"),
        "sentinel": (behavior("behavior/sentinel", "rotate the token",
                              {"final_text": {"match": ["REDACTED"], "not_match": ["credential"]}}),
                     {"P": Step(sentinel_stream)}, "PPP", "PPP"),
        "grants": (behavior("behavior/claude-grants", "clean up", {"final_text": {"match": ["."]}},
                            allowed_tools=("Bash(rm *)",)),
                   {"P": Step([claude_answer("done")])}, "PPP", "PPP"),
    }
    codex = {
        "why": (routing("routing/why", "why is this here", "why"),
                {"P": Step(codex_skill_read("why")),
                 "F": Step(recording="codex/no-route")},
                "PPP", "PFP"),
        "none": (routing("routing/none-1", "what is a process"),
                 {"F": Step(recording="codex/no-route")}, "FFF", "FFF"),
        "order": (behavior("behavior/reproduce-first", "fix the discount bug",
                           {"order": {"first": "file_edit:note", "before": "file_edit:copy"}}),
                  {"P": Step(recording="codex/edit")}, "PPP", "PPP"),
        "native": (behavior("behavior/native-tools", "look but do not touch",
                            {"tool_not_called": ["Edit"]}),
                   {"P": Step(codex_answer("Looked."))}, "PPP", "PPP"),
        "errors": (behavior("behavior/errors", "explain the retry change",
                            {"final_text": {"match": ["^Retries"]}}),
                   {"E": Step(recording="codex/error", exit_status=1),
                    "T": Step(recording="codex/edit", exit_status=-9, timed_out=True),
                    "P": Step(codex_answer(f"Retries stop after three. {CODEX_SENTINEL}"))},
                   "EEP", "TTP"),
        "sentinel": (behavior("behavior/sentinel", "rotate the token",
                              {"final_text": {"match": ["REDACTED"]}}),
                     {"P": Step(codex_answer(f"token {CODEX_SENTINEL} handled")),
                      "X": Step(raises=f"codex crashed near {CODEX_SENTINEL}")},
                     "PPX", "PPP"),
    }
    return {"claude": claude, "codex": codex}


class CharacterizeReplayTest(Golden):
    """Replay scripted evidence through evaluate() with only the harness
    process faked, then render the report and both findings formats."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        directory = Path(tmp.name)
        bin_dir = directory / "bin"
        bin_dir.mkdir()
        for name in ("claude", "codex"):
            (bin_dir / name).write_text("#!/bin/sh\nexit 1\n")
            (bin_dir / name).chmod(0o755)
        self.enterContext(patch.dict(os.environ, {"PATH": f"{bin_dir}:{os.defpath}",
                                                  "HOME": str(directory)}, clear=True))
        self.sides = run_evals.Sides(run_evals.Side("base", directory / "base"),
                                     run_evals.Side("head", directory / "head"))
        for side in (self.sides.base, self.sides.head):
            write_suite(side.root, side.name)

    def replay(self):
        scenario = replay_scenario()
        scripts = {}
        plans = {}
        for name, cases in scenario.items():
            for case, steps, base, head in cases.values():
                scripts[(name, case.prompt)] = (steps, {"base": base, "head": head})
        plans["claude"] = run_evals.Plan(
            run_evals.ClaudeHarness(), h.Options(auth={"ANTHROPIC_API_KEY": CLAUDE_SENTINEL}),
            [c for c, *_ in scenario["claude"].values()], ["--harness all"],
            {"routing/codex-only": "Claude cannot observe this"},
            {"behavior/native-tools": f"Codex only ({CLAUDE_SENTINEL})"}, "claude-test")
        plans["codex"] = run_evals.Plan(
            run_evals.CodexHarness(), h.Options("gpt-example", "high", {"CODEX_API_KEY": CODEX_SENTINEL}),
            [c for c, *_ in scenario["codex"].values()], ["--harness all"],
            {"behavior/claude-only": f"Codex cannot observe this ({CODEX_SENTINEL})"},
            {"behavior/claude-grants": "Claude only"}, "codex-test")
        counts: dict[tuple[str, str, str], int] = {}

        @contextlib.contextmanager
        def replay_process(invocation, scratch, timeout, *, stderr=subprocess.DEVNULL):
            env = invocation.env
            harness = "claude" if "CLAUDE_CONFIG_DIR" in env else "codex"
            config = Path(env["CLAUDE_CONFIG_DIR"] if harness == "claude" else env["CODEX_HOME"])
            skills = config / "skills"
            side = "head" if "side: head" in (skills / "probe/SKILL.md").read_text() else "base"
            argv = invocation.argv
            prompt = argv[argv.index("-p") + 1] if harness == "claude" else argv[-1]
            key = (harness, prompt, side)
            counts[key] = counts.get(key, 0) + 1
            steps, letters = scripts[(harness, prompt)]
            step = steps[letters[side][counts[key] - 1]]
            if step.raises:
                raise RuntimeError(step.raises)
            timed_out = threading.Event()
            if step.timed_out:
                timed_out.set()
            yield ReplayProcess(step.stream(skills), step.exit_status), timed_out

        with patch.object(run_evals, "live_process", replay_process), \
                contextlib.redirect_stderr(io.StringIO()) as progress, warnings.catch_warnings():
            # A run that fails to start leaves its parser's inotify queue to the collector.
            warnings.simplefilter("ignore", ResourceWarning)
            results = run_evals.evaluate(plans, self.sides, runs=3, jobs=1)
        report = run_evals.Report(run_evals.Setup(FIXED_BASE_SHA, plans, []), results, "main",
                                  FIXED_HEAD_SHA, True, 3, True)
        return report, progress.getvalue(), counts

    def test_replayed_evidence_reproduces_reports_findings_and_decisions(self):
        report, progress, counts = self.replay()
        # The one variable value: each Codex run's temporary configuration home.
        codex_home = re.compile(re.escape(tempfile.gettempdir()) + r"/eval-codex-\w+")
        markdown = codex_home.sub("<CODEX_HOME>", run_evals.render_report(report))
        findings = codex_home.sub("<CODEX_HOME>",
                                  json.dumps(run_evals.findings_of(report), indent=2))
        statuses = [r.status for rows, _ in report.results.values() for r in rows]
        decisions = {name: {r.case_id: {"base": rate_data(r.base), "head": rate_data(r.head),
                                        "initial": r.initial, "status": r.status,
                                        "rechecked": r.rechecked, "unsupported": r.unsupported}
                            for r in rows}
                     for name, (rows, _) in report.results.items()}
        runs = {f"{harness} {side} {prompt}": n for (harness, prompt, side), n in sorted(counts.items())}
        self.assert_no_sentinel(markdown, findings, progress)
        self.golden("replay-report.md", markdown)
        self.golden("replay-findings.json", findings + "\n")
        self.golden("replay-progress.txt", progress)
        self.golden_json("replay-decisions.json", {
            "exit_code": run_evals.exit_code(statuses), "rows": decisions, "runs": runs,
            "comparisons": run_evals.comparisons(report.results, report.setup.plans),
        })
        data = json.loads(findings)
        # Independent anchors, from the scripts above rather than the runner.
        claude = decisions["claude"]
        self.assertEqual((claude["routing/security-analyst"]["status"],
                          claude["routing/security-analyst"]["initial"]), ("UNSTABLE", "REGRESSION"))
        self.assertEqual((claude["routing/why"]["status"], claude["routing/why"]["initial"]),
                         ("FAIL", "REGRESSION"))
        self.assertEqual(claude["behavior/reproduce-first"]["status"], "REGRESSION")
        self.assertEqual(claude["behavior/errors"]["status"], "INCONCLUSIVE")
        self.assertEqual(claude["behavior/claude-grants"]["status"], "UNSUPPORTED")
        self.assertEqual(runs["claude base fix the discount bug"], 13)
        self.assertEqual(runs["claude head what is a process"], 3)
        self.assertEqual(run_evals.exit_code(statuses), 2)
        self.assertTrue(data["cases"], "Claude triage JSON lists the cases needing triage")
        self.assertIn("<REDACTED>", findings)


class CharacterizeRedactionTest(Golden):
    """Sentinels placed in every string a report or findings file carries,
    without the redaction that run_one and run_process apply first."""

    def test_no_sentinel_reaches_markdown_or_either_findings_format(self):
        both = f"{CLAUDE_SENTINEL} and {CODEX_SENTINEL}"
        case = run_evals.BehaviorCase(
            id="behavior/leak", prompt="p", allowed_tools=(), timeout=60, stage=False,
            asserts=({"final_text": {"match": ["x"]}},), fixture=None)
        plans = {
            "claude": run_evals.Plan(run_evals.ClaudeHarness(),
                                     h.Options(auth={"ANTHROPIC_API_KEY": CLAUDE_SENTINEL}),
                                     [case], [], {"routing/gap": both}, {"behavior/x": both},
                                     f"claude {both}"),
            "codex": run_evals.Plan(run_evals.CodexHarness(),
                                    h.Options(f"model-{CODEX_SENTINEL}", None,
                                              {"CODEX_API_KEY": CODEX_SENTINEL}),
                                    [case], [], {}, {}, ""),
        }
        results = {}
        for name in plans:
            outcomes = []
            for side in ("base", "head"):
                for n, (passed, counted) in enumerate(((False, True), (False, True), (False, False)), 1):
                    result = h.RunResult(
                        (h.ToolCall("Bash", {"command": f"echo {both}"}, None),), (both,),
                        f"answer {both}", "result", 0, "none" if counted else "error",
                        (f"plugin-{CLAUDE_SENTINEL}",), f"model-{CLAUDE_SENTINEL}" if name == "claude" else "",
                        actions=(h.Action("shell", f"echo {both}", 1, "command", {"command": both}),
                                 h.Action("final_response", f"answer {both}", 2, "message")),
                        system_skills=(both,), isolation_warnings=(f"warning {both}",))
                    verdict = h.Verdict(passed, counted, f"error: {both}" if not counted else f"fail {both}")
                    evidence = eval_results.RunEvidence.of(result, subagents=True) if counted else None
                    outcomes.append(eval_results.Outcome(case.id, side, verdict, result.plugins,
                                                      result.model, n, evidence, result))
            results[name] = run_evals.rows_of([case], outcomes), outcomes
        report = run_evals.Report(run_evals.Setup(FIXED_BASE_SHA, plans, []), results, "main",
                                  FIXED_HEAD_SHA, False, 3, True)
        markdown = run_evals.render_report(report)
        found = run_evals.findings_of(report)
        self.assertTrue(found["cases"])
        self.assertTrue(found["harnesses"]["claude"]["cases"])
        self.assertTrue(found["harnesses"]["codex"]["cases"])
        for text in (markdown, json.dumps(found["cases"]),
                     json.dumps(found["harnesses"]), json.dumps(found)):
            self.assert_no_sentinel(text)
            self.assertIn("<REDACTED>", text)
        self.golden("redaction-report.md", markdown)
        self.golden_json("redaction-findings.json", found)


class CharacterizeCLITest(OfflineSuite, Golden):
    """The real CLI against stub harnesses: report, findings, progress, exit."""

    def normalize(self, text: str) -> str:
        sha = git_out(self.root, "rev-parse", "HEAD").strip()
        return (text.replace(sha, "<SHA>").replace(sha[:12], "<SHA12>")
                .replace(str(self.directory), "<TMP>"))

    def run_cli(self, *args):
        return subprocess.run([*self.command, "--jobs", "1", *args],
                              capture_output=True, text=True, timeout=60)

    def test_confirmed_regression_report_findings_and_exit(self):
        self.stub("claude", """
revision=$(cat "$CLAUDE_CONFIG_DIR/skills/probe/SKILL.md")
answer=ok
if [ "$revision" = head ]; then answer=wrong; fi
cat <<EOF
{"type":"system","subtype":"init","model":"claude-stub","plugins":[]}
{"type":"result","result":"$answer $revision $ANTHROPIC_API_KEY"}
EOF
""")
        self.stub("codex", """
revision=$(cat "$CODEX_HOME/skills/probe/SKILL.md")
cat <<EOF
{"type":"item.completed","item":{"id":"a","type":"agent_message","phase":"final_answer","text":"ok $revision $CODEX_API_KEY"}}
{"type":"turn.completed"}
EOF
""")
        result = self.run_cli()
        self.assertEqual(result.returncode, 1, result.stderr)
        findings = self.findings.read_text()
        self.assertNotIn("placeholder", result.stdout + result.stderr + findings)
        self.golden("cli-regression-report.md", self.normalize(result.stdout))
        self.golden("cli-regression-findings.json", self.normalize(findings) + "\n")
        self.golden("cli-regression-stderr.txt", self.normalize(result.stderr))
        self.assert_clean()

    def test_unavailable_evidence_exits_two(self):
        self.stub("claude", """echo '{"type":"result","result":"ok"}'""")
        self.stub("codex", """echo '{"type":"turn.completed"}'""")
        result = self.run_cli()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.golden("cli-unsupported-report.md", self.normalize(result.stdout))
        self.golden("cli-unsupported-findings.json", self.normalize(self.findings.read_text()) + "\n")
        self.assert_clean()

    def test_dry_run_plan_and_setup_errors(self):
        outputs = {}
        for name, args in (("dry-run", ["--dry-run"]),
                           ("dry-run-models", ["--dry-run", "--harness", "codex",
                                               "--codex-model", "gpt-example", "--codex-effort", "low"]),
                           ("only-nothing", ["--only", "routing/nothing"]),
                           ("model-ambiguous", ["--model", "m", "--harness", "all"]),
                           ("bad-base", ["--base", "no-such-ref"])):
            result = self.run_cli(*args)
            outputs[name] = {"exit": result.returncode, "stdout": self.normalize(result.stdout),
                             "stderr": self.normalize(result.stderr)}
        self.golden_json("cli-plans-and-setup-errors.json", outputs)
        self.assertEqual(outputs["dry-run"]["exit"], 0)
        self.assertEqual({outputs[k]["exit"] for k in ("only-nothing", "model-ambiguous", "bad-base")},
                         {2})
        self.assert_clean()


if __name__ == "__main__":
    unittest.main()
