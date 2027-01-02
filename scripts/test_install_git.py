#!/usr/bin/env python3
"""Tests for the installer's Git policy: what no repository or environment can redirect.

    python3 scripts/test_install_git.py
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import install_git  # noqa: E402

ENVIRONMENT = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com",
               "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.com"}


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True,
                          env={**os.environ, **ENVIRONMENT}).stdout.strip()


class Policy(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(os.path.realpath(scratch.name))
        self.repo = self.root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "--quiet")
        (self.repo / "file").write_text("content\n")
        git(self.repo, "add", "file")
        git(self.repo, "commit", "--quiet", "-m", "first")

    def test_inherited_git_variables_never_reach_git(self) -> None:
        other = self.root / "other"
        with mock.patch.dict(os.environ, {"GIT_DIR": str(other), "GIT_CONFIG_PARAMETERS": "'core.bare'='true'",
                                          "GIT_INDEX_FILE": str(other / "index")}):
            environ = install_git.environment()
            result = install_git.run(["rev-parse", "--absolute-git-dir"], work_tree=self.repo)
        self.assertNotIn("GIT_DIR", environ)
        self.assertNotIn("GIT_CONFIG_PARAMETERS", environ)
        self.assertEqual(result.stdout.decode().strip(), str(self.repo / ".git"))

    def test_user_configuration_is_not_read(self) -> None:
        home = self.root / "home"
        home.mkdir()
        (home / ".gitconfig").write_text("[alias]\n\tshown = log\n")
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            result = install_git.run(["config", "--get", "alias.shown"], work_tree=self.repo)
        self.assertNotEqual(result.returncode, 0)

    def test_a_personal_attributes_file_is_not_read(self) -> None:
        home = self.root / "home"
        (home / ".config" / "git").mkdir(parents=True)
        (home / ".config" / "git" / "attributes").write_text("* eol=crlf\n")
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            result = install_git.run(["check-attr", "eol", "--", "file"], work_tree=self.repo)
        self.assertEqual(result.returncode, 0)
        self.assertIn(b"eol: unspecified", result.stdout)

    def test_history_rewrites_are_ignored(self) -> None:
        for setting in ("core.useReplaceRefs=false", "core.commitGraph=false", "core.hooksPath=/dev/null",
                        "core.fsmonitor=false", "core.untrackedCache=false"):
            self.assertIn(setting, install_git.SETTINGS)
        environ = install_git.environment()
        self.assertEqual((environ["GIT_NO_REPLACE_OBJECTS"], environ["GIT_GRAFT_FILE"]), ("1", os.devnull))

    def test_no_transport_is_allowed_offline(self) -> None:
        remote = self.root / "remote.git"
        git(self.root, "clone", "--quiet", "--bare", str(self.repo), str(remote))
        offline = install_git.run(["ls-remote", remote.as_uri()], work_tree=self.repo)
        self.assertNotEqual(offline.returncode, 0)
        online = install_git.run(["ls-remote", remote.as_uri()], work_tree=self.repo, network=True)
        self.assertEqual(online.returncode, 0, install_git.detail(online))

    def test_configuration_that_runs_programs_is_reported(self) -> None:
        self.assertEqual(install_git.unsafe_config(self.repo / ".git"), [])
        for key, value in (("filter.x.clean", "cat"), ("include.path", "/dev/null"),
                           ("core.sshCommand", "ssh"), ("diff.x.textconv", "cat")):
            git(self.repo, "config", key, value)
        found = install_git.unsafe_config(self.repo / ".git")
        self.assertEqual(sorted(k.lower() for k in found),
                         ["core.sshcommand", "diff.x.textconv", "filter.x.clean", "include.path"])

    def test_a_worktree_is_judged_by_its_shared_configuration(self) -> None:
        worktree = self.root / "worktree"
        git(self.repo, "worktree", "add", "--quiet", str(worktree))
        git(self.repo, "config", "filter.x.clean", "cat")
        git_dir = Path(git(worktree, "rev-parse", "--absolute-git-dir"))
        self.assertEqual(install_git.unsafe_config(git_dir), ["filter.x.clean"])


if __name__ == "__main__":
    unittest.main()
