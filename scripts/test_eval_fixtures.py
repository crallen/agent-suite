#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Offline tests for eval fixtures: validation and the scratch Git
repositories built from them.

    scripts/test_eval_fixtures.py        run every test
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

import eval_fixtures
from eval_results import SetupError
from test_eval_results import loaded_suite_modules


def git_out(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                          text=True, check=True).stdout


class ImportDirectionTest(unittest.TestCase):
    def test_fixtures_depend_only_on_shared_results(self):
        self.assertEqual(loaded_suite_modules("eval_fixtures"),
                         ["eval_fixtures", "eval_harness", "eval_results"])


class NamedFixtureTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.evals = self.root / "evals"
        (self.evals / "fixtures" / "repo" / "before").mkdir(parents=True)

    def test_a_relative_path_under_evals_resolves_to_its_directory(self):
        self.assertEqual(eval_fixtures.named_fixture(self.evals, "fixtures/repo", "case"),
                         (self.evals / "fixtures" / "repo").resolve())

    def test_a_path_outside_evals_or_not_a_string_is_refused(self):
        (self.root / "outside" / "before").mkdir(parents=True)
        for value in ("../outside", str(self.root / "outside"), "", 3):
            with self.subTest(value=value), self.assertRaisesRegex(SetupError, "^case: fixture"):
                eval_fixtures.named_fixture(self.evals, value, "case")

    def test_a_fixture_without_before_is_refused(self):
        (self.evals / "fixtures" / "empty").mkdir()
        with self.assertRaisesRegex(SetupError, "before/"):
            eval_fixtures.named_fixture(self.evals, "fixtures/empty", "case")

    def test_a_symlink_inside_any_fixture_part_is_refused(self):
        (self.root / "secret").write_text("token\n")
        (self.evals / "fixtures" / "repo" / "after").mkdir()
        (self.evals / "fixtures" / "repo" / "after" / "x").symlink_to(self.root / "secret")
        with self.assertRaisesRegex(SetupError, "case: fixture holds a symlink, after/x"):
            eval_fixtures.reject_symlinks(self.evals / "fixtures" / "repo", "case")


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
        eval_fixtures.prepare_fixture(self.fixture, self.scratch, stage=False)
        self.assertEqual(git_out(self.scratch, "rev-list", "--count", "HEAD").strip(), "1")
        self.assertEqual(git_out(self.scratch, "log", "-1", "--format=%an <%ae>").strip(),
                         "evals <evals@localhost>")
        self.assertEqual(git_out(self.scratch, "config", "--local", "user.name").strip(), "evals")
        self.assertEqual(git_out(self.scratch, "show", "HEAD:a.txt"), "one\n")
        self.assertEqual(git_out(self.scratch, "show", "HEAD:sub/c.txt"), "c\n")

    def test_after_overlays_as_unstaged_changes(self):
        eval_fixtures.prepare_fixture(self.fixture, self.scratch, stage=False)
        self.assertEqual(self.status(), [" M a.txt", "?? b.txt"])
        self.assertEqual((self.scratch / "a.txt").read_text(), "two\n")

    def test_after_overlays_as_staged_changes_when_stage_is_set(self):
        eval_fixtures.prepare_fixture(self.fixture, self.scratch, stage=True)
        self.assertEqual(self.status(), ["A  b.txt", "M  a.txt"])

    def test_branch_and_main_leave_feature_checked_out_with_main_moved_on(self):
        for path, body in {"branch/a.txt": "branch\n", "main/d.txt": "later\n"}.items():
            (self.fixture / path).parent.mkdir(parents=True, exist_ok=True)
            (self.fixture / path).write_text(body)
        eval_fixtures.prepare_fixture(self.fixture, self.scratch, stage=False)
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
        eval_fixtures.prepare_fixture(self.fixture, self.scratch, stage=False)
        self.assertIn(" M a.txt", self.status())

    def test_no_fixture_is_an_empty_repo_with_identity_and_no_commit(self):
        eval_fixtures.prepare_fixture(None, self.scratch, stage=False)
        self.assertEqual(git_out(self.scratch, "config", "--local", "user.email").strip(),
                         "evals@localhost")
        head = subprocess.run(["git", "-C", str(self.scratch), "rev-parse", "--verify", "HEAD"],
                              capture_output=True)
        self.assertNotEqual(head.returncode, 0)
        self.assertEqual([p.name for p in self.scratch.iterdir()], [".git"])


if __name__ == "__main__":
    unittest.main()
