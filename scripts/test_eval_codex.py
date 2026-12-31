#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Offline checks against sanitized Codex CLI streams."""

import json
import sys
import tempfile
import tomllib
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

sys.dont_write_bytecode = True

from eval_codex import CodexHarness
from eval_harness import BehaviorCase, Options, RoutingCase, UnsupportedAssertion

RECORDINGS = Path(__file__).resolve().parents[1] / "evals/recordings/codex"
ROUTE = RoutingCase("route", "test", frozenset({"alpha"}))
BEHAVIOR = BehaviorCase("test", "test", (), 10, False, (), None)


def replay(name, case=BEHAVIOR):
    parser = CodexHarness().parser(case)
    for line in (RECORDINGS / f"{name}.jsonl").read_text().splitlines():
        if parser.feed(line):
            break
    return parser.finish(None, False)


class StreamTests(unittest.TestCase):

    def test_completed_reads_preserve_repeated_and_simultaneous_routes(self):
        result = replay("routing", ROUTE)
        self.assertIsNone(result.execution_verdict())
        self.assertEqual(result.routes, ("alpha", "alpha", "beta"))
        self.assertEqual(result.final_text, "amber\nblue")
        self.assertEqual([a.kind for a in result.actions],
                         ["shell", "file_read", "skill_load", "shell", "file_read",
                          "skill_load", "file_read", "skill_load", "final_response"])
        self.assertEqual(result.actions[5].sequence, result.actions[7].sequence)

    def test_patch_paths_share_one_sequence(self):
        result = replay("edit")
        edits = [a for a in result.actions if a.kind == "file_edit"]
        self.assertEqual([a.subject for a in edits], ["copy.txt", "note.txt"])
        with self.assertRaises(UnsupportedAssertion):
            edits[0].precedes(edits[1])
        self.assertEqual(result.final_text, "done")
        self.assertEqual([a.subject for a in result.actions if a.kind == "file_read"],
                         ["note.txt", "copy.txt"])

    def test_three_outer_calls_close_the_window_even_with_nested_commands(self):
        result = replay("no-route", ROUTE)
        self.assertEqual(result.routes, ())
        self.assertEqual(result.final_text, "green")
        self.assertIsNone(result.execution_verdict())
        with self.assertRaises(UnsupportedAssertion):
            result.capabilities.require_negative_routing()
        parser = CodexHarness().parser(ROUTE)
        for i in range(3):
            for phase in ("started", "completed"):
                stop = parser.feed(json.dumps({"type": f"item.{phase}", "item": {
                    "type": "tool_call", "tool": "exec", "id": str(i)}}))
                self.assertEqual(stop, i == 2 and phase == "completed")
        self.assertIsNone(parser.finish(-15, False).execution_verdict())

    def test_errors_and_truncated_streams_are_uncounted_even_after_output(self):
        failed = replay("error")
        self.assertEqual(failed.error_class, "error")
        self.assertIn("no-such-model", failed.final_text)
        parser = CodexHarness().parser(BEHAVIOR)
        for line in (RECORDINGS / "edit.jsonl").read_text().splitlines()[:-1]:
            parser.feed(line)
        self.assertEqual(parser.finish(0, False).error_class, "error")
        self.assertEqual(parser.finish(-15, True).error_class, "timeout")
        parser.feed('{"type":"turn.completed"}')
        self.assertEqual(parser.finish(1, False).error_class, "error")
        parser.feed("bad json")
        self.assertEqual(parser.finish(0, False).error_class, "error")


class ConfigurationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.harness = CodexHarness()
        self.platform = self.root / "platforms/codex"
        (self.platform / "skills").mkdir(parents=True)
        (self.platform / "AGENTS.md").write_text("index")
        self.skill = self.root / "skills/alpha"
        self.skill.mkdir(parents=True)
        (self.skill / "SKILL.md").write_text("revision one")
        (self.platform / "skills/alpha").symlink_to("../../../skills/alpha")

    def test_batched_reads_require_output_from_selected_revision(self):
        skill = "---\nname: alpha\ndescription: Fixture skill\n---\n\nRead the fixture."
        (self.skill / "SKILL.md").write_text(skill)
        with self.harness.prepare(self.root) as config:
            for output, expected in [(skill + "\nother output", ("alpha",)),
                                     ("SKILL.md", ()), (skill.replace("alpha", "beta"), ())]:
                parser = self.harness.parser(ROUTE, config=config, fixture=self.root)
                item = {"id": "a", "type": "command_execution", "status": "completed",
                        "command": f"d={config.config}/skills; cat $d/alpha/SKILL.md; ls",
                        "exit_code": 0, "aggregated_output": output}
                for phase in ("started", "completed"):
                    parser.feed(json.dumps({"type": f"item.{phase}", "item": item}))
                parser.feed('{"type":"turn.completed"}')
                result = parser.finish(0, False)
                self.assertEqual(result.routes, expected)
                self.assertNotIn("Fixture skill", repr(result))

    def test_home_relative_skill_reads_still_require_matching_content(self):
        skill = "---\nname: alpha\ndescription: Fixture skill\n---\n"
        (self.skill / "SKILL.md").write_text(skill)
        with self.harness.prepare(self.root) as config:
            parser = self.harness.parser(ROUTE, config=config)
            for root in ("~", "$HOME", "${HOME}"):
                item = {"command": f"cat {root}/.codex/skills/alpha/SKILL.md"}
                self.assertEqual(parser._batched_reads(item), [])
                item["aggregated_output"] = skill
                self.assertEqual(parser._batched_reads(item), [config.config / "skills/alpha/SKILL.md"])
            parser.finish(0, False)

    def test_sessions_get_private_snapshots_of_the_selected_revision(self):
        with self.harness.prepare(self.root) as first:
            (self.skill / "SKILL.md").write_text("revision two")
            with self.harness.prepare(self.root) as second:
                self.assertNotEqual(first.home, second.home)
                self.assertEqual((first.config / "AGENTS.md").read_text(), "index")
                self.assertEqual((first.config / "skills/alpha/SKILL.md").read_text(), "revision one")
                self.assertEqual((second.config / "skills/alpha/SKILL.md").read_text(), "revision two")
        self.assertFalse(first.home.exists())

    def test_rejects_links_outside_the_revision_including_nested_links(self):
        (self.skill / "reference").symlink_to(self.platform / "AGENTS.md")
        with self.assertRaises(ValueError), self.harness.prepare(self.root):
            pass
        (self.skill / "reference").unlink()
        (self.platform / "skills/other").symlink_to(self.skill)
        with self.assertRaises(ValueError), self.harness.prepare(self.root):
            pass

    def test_invocation_restricts_credentials_and_workspace_writes(self):
        options = Options("gpt-test", "high", {"CODEX_API_KEY": "fixture", "ANTHROPIC_API_KEY": "other"})
        with self.harness.prepare(self.root) as config:
            case = replace(BEHAVIOR, permissions="workspace-write")
            invocation = self.harness.command(case, config, options)
            self.assertEqual(invocation.env["CODEX_API_KEY"], "fixture")
            self.assertNotIn("ANTHROPIC_API_KEY", invocation.env)
            self.assertNotIn("fixture", repr(invocation))
            self.assertEqual(invocation.env["HOME"], str(config.home))
            self.assertEqual(invocation.env["CODEX_HOME"], str(config.config))
            for flag in ("--json", "--ephemeral", "--skip-git-repo-check", "--no-subagents"):
                self.assertIn(flag, invocation.argv)
            for flag, value in (("--sandbox", "workspace-write"), ("--effort", "high"),
                                ("--model", "gpt-test")):
                self.assertEqual(invocation.argv[invocation.argv.index(flag) + 1], value)
            policy = tomllib.loads((config.config / "config.toml").read_text())
            self.assertEqual(policy["approval_policy"], "never")
            self.assertEqual(policy["shell_environment_policy"]["inherit"], "none")
            self.assertNotIn("CODEX_API_KEY", policy["shell_environment_policy"]["set"])
            self.assertTrue(policy["sandbox_workspace_write"]["exclude_slash_tmp"])
            with self.assertRaises(UnsupportedAssertion):
                self.harness.command(replace(case, permissions="git-write"), config, options)

    def test_preflight_rejects_missing_auth_invalid_effort_and_incompatible_cli(self):
        with self.assertRaisesRegex(ValueError, "CODEX_API_KEY"):
            self.harness.preflight(Options())
        options = Options(auth={"CODEX_API_KEY": "fixture"})
        with self.assertRaisesRegex(ValueError, "effort"):
            self.harness.preflight(replace(options, effort="extreme"))
        with patch("subprocess.check_output", return_value="codex-cli 0.1"):
            with self.assertRaisesRegex(ValueError, "--json"):
                self.harness.preflight(options)

    def test_only_this_sessions_installed_skills_can_route(self):
        with self.harness.prepare(self.root) as config:
            parser = self.harness.parser(ROUTE, config=config, fixture=self.root)
            skills = config.config / "skills"
            system = skills / ".system/example"
            system.mkdir(parents=True)
            (system / "SKILL.md").write_text("built in")
            for i, path in enumerate((skills / "alpha", system, self.skill)):
                command = f"cat {path}/SKILL.md"
                item = {"id": str(i), "type": "command_execution", "command": command}
                parser.feed(json.dumps({"type": "item.started", "item": item}))
                item.update(status="completed", exit_code=0)
                stop = parser.feed(json.dumps({"type": "item.completed", "item": item}))
            self.assertTrue(stop)
            result = parser.finish(-15, False)
            self.assertEqual(result.routes, ("alpha",))
            self.assertEqual(result.system_skills, ("example",))
            self.assertTrue(result.isolation_warnings)
            self.assertEqual(result.actions[1].subject, "skills/alpha/SKILL.md")

    def test_rejects_unenforceable_tool_rules_and_fixture_configuration(self):
        options = Options(auth={"CODEX_API_KEY": "fixture"})
        with self.harness.prepare(self.root) as config:
            with self.assertRaises(UnsupportedAssertion):
                self.harness.command(replace(BEHAVIOR, allowed_tools=("Read",)), config, options)
            fixture = self.root / "fixture"
            (fixture / "before/.codex").mkdir(parents=True)
            with self.assertRaises(UnsupportedAssertion):
                self.harness.command(replace(ROUTE, fixture=fixture), config, options)

    def test_opaque_commands_cannot_prove_absence_of_file_actions(self):
        parser = self.harness.parser(BEHAVIOR)
        item = {"id": "a", "type": "command_execution", "command": "python3 check.py"}
        parser.feed(json.dumps({"type": "item.started", "item": item}))
        item.update(status="completed", exit_code=0)
        parser.feed(json.dumps({"type": "item.completed", "item": item}))
        parser.feed('{"type":"turn.completed"}')
        result = parser.finish(0, False)
        result.capabilities.require("shell")
        for kind in ("skill_load", "file_read", "file_edit", "agent_start", "final_response"):
            with self.assertRaises(UnsupportedAssertion):
                result.capabilities.require(kind)

    def test_each_cli_has_private_temp_space_outside_its_config(self):
        with self.harness.prepare(self.root) as config:
            options = Options(auth={"CODEX_API_KEY": "fixture"})
            invocation = self.harness.command(ROUTE, config, options)
            tmp = Path(invocation.env["TMPDIR"])
            self.assertTrue(tmp.is_dir())
            self.assertTrue(tmp.is_relative_to(config.home))
            self.assertFalse(config.config.is_relative_to(tmp))

    def test_failed_or_ambiguous_reads_never_establish_a_route(self):
        for command, status in (("cat skills/alpha/SKILL.md", "failed"),
                                ("echo cat skills/alpha/SKILL.md", "completed"),
                                ("cat skills/alpha/SKILL.md; true", "completed"),
                                ("cat skills/../SKILL.md", "completed")):
            with self.subTest(command=command):
                parser = self.harness.parser(ROUTE)
                item = {"id": "a", "type": "command_execution", "command": command}
                parser.feed(json.dumps({"type": "item.started", "item": item}))
                item.update(status=status, exit_code=int(status == "failed"))
                parser.feed(json.dumps({"type": "item.completed", "item": item}))
                parser.feed('{"type":"turn.completed"}')
                self.assertEqual(parser.finish(0, False).routes, ())


if __name__ == "__main__":
    unittest.main()
