#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Offline Claude adapter tests."""

import json
import os
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

sys.dont_write_bytecode = True

import eval_claude as claude
import eval_harness as h

ROOT = Path(__file__).resolve().parents[1]
ROUTING = h.RoutingCase("routing/test", "test", frozenset())


class ClaudeTest(unittest.TestCase):
    def test_agent_recording_stops_before_child_and_retains_native_call(self):
        parser = claude.ClaudeHarness().parser(ROUTING)
        with (ROOT / "evals/recordings/route-agent.jsonl").open() as lines:
            self.assertTrue(any(parser.feed(line) for line in lines))
        result = parser.finish(-15, False)
        self.assertIsInstance(result, h.RunResult)
        self.assertIsInstance(result.tool_calls[-1], h.ToolCall)
        self.assertEqual(result.error_class, "none")
        self.assertEqual(result.actions[-1].kind, "agent_start")
        self.assertEqual(result.actions[-1].subject, result.routes[-1])
        self.assertTrue(result.capabilities.complete_routing)

    def test_actions_keep_child_context_and_only_last_result(self):
        parser = claude.ClaudeHarness().parser(
            h.BehaviorCase("behavior/test", "test", (), 20, False, (), None))
        parser.feed('{"type":"system","subtype":"init","cwd":"/fixture"}')
        parser.feed('{"type":"result","result":"intermediate"}')
        for name, args in [("Read", {"file_path": "/fixture/test.py"}),
                           ("Bash", {"command": "python3 -m unittest"}),
                           ("Edit", {"file_path": "./test.py"}),
                           ("Write", {"file_path": "/fixture/app.py"})]:
            block = {"type": "tool_use", "id": name, "name": name, "input": args}
            self.assertFalse(parser.feed(json.dumps({"type": "assistant",
                "parent_tool_use_id": "fork", "message": {"content": [block]}})))
        parser.feed('{"type":"user","parent_tool_use_id":"fork","message":{"content":'
                    '[{"type":"tool_result","tool_use_id":"Read","content":"data"}]}}')
        parser.feed('{"type":"result","result":"done"}')
        actions = parser.finish(0, False).actions
        self.assertEqual([(a.kind, a.subject) for a in actions], [
            ("file_read", "test.py"), ("shell", "python3 -m unittest"),
            ("file_edit", "test.py"), ("file_edit", "app.py"), ("final_response", "done")])
        self.assertTrue(actions[1].precedes(actions[2]))
        self.assertEqual(actions[2].parent_tool_use_id, "fork")
        self.assertEqual(actions[2].arguments, {"file_path": "./test.py"})
    def test_multiple_skill_reads_share_one_call_and_ignore_unrelated_files(self):
        parser = claude.ClaudeHarness().parser(ROUTING)
        for name, args in [
            ("Read", {"file_path": "/docs/unrelated/SKILL.md"}),
            ("Bash", {"command": "cat ~/.claude/skills/why/SKILL.md skills/grill/SKILL.md"}),
            ("Read", {"file_path": "skills/why/reference/notes.md"}),
        ]:
            block = {"type": "tool_use", "id": name, "name": name, "input": args}
            stopped = parser.feed(json.dumps({"type": "assistant", "message": {"content": [block]}}))
        self.assertFalse(stopped)
        self.assertTrue(parser.feed('{"type":"user","message":{"content":'
                                    '[{"type":"tool_result","tool_use_id":"Bash","content":"data"}]}}'))
        result = parser.finish(-15, False)
        self.assertEqual(result.routes, ("why", "grill"))
        loads = [a for a in result.actions if a.kind == "skill_load"]
        self.assertEqual([a.subject for a in loads], ["why", "grill"])
        self.assertEqual(loads[0].sequence, loads[1].sequence)
    def test_prepare_is_private_per_run_and_cleans_up(self):
        adapter = claude.ClaudeHarness()
        with adapter.prepare(ROOT) as a, adapter.prepare(ROOT) as b:
            self.assertNotEqual(a.home, b.home)
            self.assertNotEqual(a.config, b.config)
            self.assertEqual((a.home / ".claude/skills/why").resolve(), ROOT / "skills/why")
        self.assertFalse(a.config.exists())
        self.assertFalse(b.home.exists())
    def test_skill_file_cannot_link_to_another_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "-q", tmp], check=True)
            platform = root / "platforms/claude"
            platform.mkdir(parents=True)
            (platform / "settings.json.example").write_text("{}")
            skill = root / "skills/why"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").symlink_to(ROOT / "skills/why/SKILL.md")
            with self.assertRaisesRegex(ValueError, "why"):
                with claude.ClaudeHarness().prepare(root):
                    pass
    def test_preflight_checks_auth_and_rejects_codex_effort(self):
        adapter = claude.ClaudeHarness()
        with patch("shutil.which", return_value="/bin/true"):
            with self.assertRaisesRegex(ValueError, "setup-token"):
                adapter.preflight(h.Options(auth={"CODEX_API_KEY": "other"}))
            auth = {"ANTHROPIC_API_KEY": "fixture"}
            with self.assertRaisesRegex(ValueError, "effort"):
                adapter.preflight(h.Options(auth=auth, effort="high"))
            adapter.preflight(h.Options(auth=auth))
    def test_preflight_rejects_unavailable_isolation_before_launching_claude(self):
        adapter = claude.ClaudeHarness()
        with patch("shutil.which", return_value="/bin/true"), \
                patch("subprocess.run", side_effect=PermissionError) as run:
            with self.assertRaisesRegex(ValueError, "bwrap"):
                adapter.preflight(h.Options(auth={"ANTHROPIC_API_KEY": "fixture"}))
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0][0], "/usr/bin/bwrap")

    def test_routing_invocation_is_read_only_and_uses_only_selected_credentials(self):
        config = h.Configuration(ROOT, Path("/cfg"), Path("/home-tmp"))
        options = h.Options("fixture-model", auth={"ANTHROPIC_API_KEY": "selected",
                                                  "CODEX_API_KEY": "other"})
        parent = {"OPENAI_API_KEY": "other", "CODEX_HOME": "/outer",
                  "ANTHROPIC_AUTH_TOKEN": "other", "GIT_DIR": "/outer/.git"}
        with patch.dict("os.environ", parent, clear=True), patch("shutil.which", return_value="/bin/claude"):
            invocation = claude.ClaudeHarness().command(ROUTING, config, options)
            assertions = claude.assertion_env(config.config, config.home)
        self.assertEqual(invocation.env, {"PATH": os.defpath, "HOME": "/home-tmp", "CLAUDE_CONFIG_DIR": "/cfg",
                                          "ANTHROPIC_API_KEY": "selected"})
        self.assertEqual(assertions, {"HOME": "/home-tmp", "CLAUDE_CONFIG_DIR": "/cfg"})
        argv = invocation.argv
        self.assertIn("fixture-model", argv)
        self.assertIn("dontAsk", argv)
        self.assertIn("--no-session-persistence", argv)
        self.assertEqual(argv[argv.index("--setting-sources") + 1], "user")
        denied = argv[argv.index("--disallowedTools") + 1:]
        for name in ("Bash", "Edit", "Write", "NotebookEdit"):
            self.assertIn(name, denied)
    def test_write_profiles_keep_scoped_allowlists_and_protect_git(self):
        config = h.Configuration(ROOT, Path("/cfg"), Path("/home-tmp"))
        adapter = claude.ClaudeHarness()
        for profile, tools in [
            ("workspace-write", ("Read", "Edit", "Bash(python3 -m unittest*)")),
            ("git-write", ("Read", "Bash(git *)")),
        ]:
            case = h.BehaviorCase("behavior/test", "test", tools, 30, False, (), None, profile)
            with patch("shutil.which", return_value="/bin/claude"):
                argv = adapter.command(case, config, h.Options()).argv
            self.assertEqual(argv[argv.index("--allowedTools") + 1:], tools)
            denied = argv[argv.index("--disallowedTools") + 1:argv.index("--allowedTools")]
            self.assertNotIn("Bash", denied)
            self.assertNotIn("Edit", denied)
            self.assertEqual("Edit(./.git/**)" in denied, profile == "workspace-write")
    def test_incompatible_tool_grants_are_unsupported(self):
        config = h.Configuration(ROOT, Path("/cfg"), Path("/home-tmp"))
        for profile, tool in [("read-only", "Edit"), ("read-only", "Bash(sh *)"),
                              ("workspace-write", "Bash(git *)"), ("git-write", "Bash")]:
            case = h.BehaviorCase("behavior/test", "test", (tool,), 30, False, (), None, profile)
            with self.subTest(tool=tool), self.assertRaises(h.UnsupportedAssertion):
                claude.ClaudeHarness().command(case, config, h.Options())
    def test_lost_event_cannot_establish_a_negative_route(self):
        parser = claude.ClaudeHarness().parser(ROUTING)
        parser.feed('{"type":"assistant","message":')
        parser.feed('{"type":"result","result":"done"}')
        with self.assertRaises(h.UnsupportedAssertion):
            parser.finish(0, False).capabilities.require_negative_routing()

if __name__ == "__main__":
    unittest.main()
