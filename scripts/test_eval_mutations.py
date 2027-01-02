#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml"]
# ///
"""Exercise live Codex fixture evidence without invoking a model."""

import json
import mmap
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

import eval_assertions
import eval_cases
from eval_codex import CodexHarness
from eval_harness import RoutingCase, UnsupportedAssertion
from eval_test_support import ROOT


@unittest.skipUnless(sys.platform == "linux", "requires inotify")
class MutationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / "existing.py").write_text("initial")
        self.case = eval_cases.load_behavior(ROOT / "evals/behavior/impl-test-first", "codex")
        self.parser = CodexHarness().parser(self.case, fixture=self.root)

    def command(self, *paths):
        item = {"id": "a", "type": "command_execution", "command": "python3 check.py"}
        self.parser.feed(json.dumps({"type": "item.started", "item": item}))
        for path in paths:
            (self.root / path).write_text("edited")
        item.update(status="completed", exit_code=0)
        self.parser.feed(json.dumps({"type": "item.completed", "item": item}))

    def finish(self):
        self.parser.feed('{"type":"turn.completed"}')
        result = self.parser.finish(0, False)
        self.assertEqual(result.error_class, "none")
        self.result = result
        self.edits = [a for a in result.actions if a.kind == "file_edit"]
        return result.capabilities

    def test_sandbox_mount_points_are_watched_before_the_first_command(self):
        paths = [f"{name}/example" for name in (".agents", ".aws", ".codex")]
        self.command(*paths)
        self.finish().require("file_edit")
        self.assertCountEqual([a.subject for a in self.edits], paths)

    def test_opaque_command_without_writes_proves_no_edit(self):
        self.command()
        caps = self.finish()
        caps.require("file_edit")
        self.assertEqual(self.edits, [])
        case = eval_cases.load_behavior(ROOT / "evals/behavior/impl-ambiguous-asks", "codex")
        [absence] = [a for a in case.asserts if "action_not_called" in a]
        self.assertIsNone(eval_assertions.check_assertion(absence, self.result, self.root, {}))
        with self.assertRaises(UnsupportedAssertion):
            caps.require("file_read")

    def test_opaque_command_without_target_open_is_a_missed_route(self):
        self.parser.finish(0, False)
        case = RoutingCase("routing/why", "go", frozenset({"why"}))
        with CodexHarness().prepare(ROOT) as config:
            for opened in (False, True):
                self.parser = CodexHarness().parser(case, config=config, fixture=self.root)
                self.parser.feed('{"type":"turn.started"}')
                if opened:
                    (config.config / "skills/why/SKILL.md").read_text()
                self.command()
                self.finish()
                verdict = eval_assertions.judge(case, self.result, self.root, {})
                self.assertFalse(verdict.passed)
                self.assertEqual(verdict.unsupported, opened)
                self.assertEqual(verdict.counted, not opened)

    def test_chain_distinguishes_unopened_workflow_from_unverified_open(self):
        self.parser.finish(0, False)
        case = eval_cases.load_behavior(ROOT / "evals/behavior/chain-composed", "codex")
        review, security = [a for a in case.asserts if "order" in a]
        with CodexHarness().prepare(ROOT) as config:
            self.parser = CodexHarness().parser(case, config=config, fixture=self.root)
            self.parser.feed('{"type":"turn.started"}')
            for name in ("code-review-checklist", "security"):
                (config.config / "skills" / name / "SKILL.md").read_text()
            self.command()
            self.finish()
            failure = eval_assertions.check_assertion(review, self.result, self.root, {})
            self.assertIn("no skill_load", failure)
            with self.assertRaises(UnsupportedAssertion):
                eval_assertions.check_assertion(security, self.result, self.root, {})

    def test_read_only_review_can_establish_no_edits_after_shell_inspection(self):
        self.parser.finish(0, False)
        case = eval_cases.load_behavior(ROOT / "evals/behavior/chain-composed", "codex")
        self.parser = CodexHarness().parser(case, fixture=self.root)
        self.command()
        self.finish().require("file_edit")
        self.assertEqual(self.edits, [])

    def test_separate_commands_preserve_order_even_when_changes_are_reverted(self):
        self.command("cache.py")
        (self.root / "cache.py").unlink()
        self.command("test_cache.py")
        self.finish().require("file_edit")
        self.assertEqual(self.edits[0].subject, "cache.py")
        self.assertEqual(self.edits[-1].subject, "test_cache.py")
        self.assertTrue(self.edits[0].precedes(self.edits[-1]))

    def test_test_first_accepts_separate_commands_after_opaque_reads(self):
        self.command()
        self.command("test_cache.py")
        self.command("cache.py")
        self.finish()
        [order] = [a for a in self.case.asserts if "order" in a]
        self.assertIsNone(eval_assertions.check_assertion(order, self.result, self.root, {}))

    def test_native_patch_is_one_atomic_operation_without_duplicate_actions(self):
        self.command()
        paths = ["test_cache.py", "cache.py"]
        item = {"id": "p", "type": "file_change", "changes": [{"path": p} for p in paths]}
        self.parser.feed(json.dumps({"type": "item.started", "item": item}))
        for path in paths:
            (self.root / path).write_text("updated")
        item["status"] = "completed"
        self.parser.feed(json.dumps({"type": "item.completed", "item": item}))
        self.finish().require("file_edit")
        self.assertCountEqual([a.subject for a in self.edits], paths)
        with self.assertRaises(UnsupportedAssertion):
            self.edits[0].precedes(self.edits[1])

    def test_buffered_patch_split_across_drains_cannot_prove_order(self):
        (self.root / "test_cache.py").write_text("updated")
        self.command()
        item = {"id": "p", "type": "file_change",
                "changes": [{"path": "test_cache.py"}, {"path": "cache.py"}]}
        self.parser.feed(json.dumps({"type": "item.started", "item": item}))
        (self.root / "cache.py").write_text("updated")
        item["status"] = "completed"
        self.parser.feed(json.dumps({"type": "item.completed", "item": item}))
        caps = self.finish()
        with self.assertRaises(UnsupportedAssertion):
            caps.require("file_edit", through=self.edits[0].sequence)

    def test_unobserved_subtree_invalidates_visibility_before_later_command(self):
        (self.root / "new").mkdir()
        self.command("new/cache.py")
        self.command("test_cache.py")
        with self.assertRaises(UnsupportedAssertion):
            self.finish().require("file_edit", through=1)

    def test_writes_after_last_event_are_observed(self):
        self.command()
        (self.root / "late.py").touch()
        self.finish().require("file_edit")
        self.assertEqual([a.subject for a in self.edits], ["late.py"])

    def test_python_test_discovery_does_not_create_unwatched_cache_directories(self):
        with CodexHarness().prepare(ROOT) as config:
            settings = tomllib.loads((config.config / "config.toml").read_text())
            env = settings["shell_environment_policy"]["set"]
            (self.root / "example.py").write_text("pass")
            subprocess.run(["python3", "-c", "import example"], cwd=self.root, env=env, check=True)
        self.finish().require("file_edit")

    def test_writable_mapping_cannot_silently_bypass_edit_checks(self):
        with (self.root / "existing.py").open("r+b") as file:
            with mmap.mmap(file.fileno(), 0) as mapped:
                mapped[0] = 65
        self.command()
        with self.assertRaises(UnsupportedAssertion):
            self.finish().require("file_edit")


if __name__ == "__main__":
    unittest.main()
