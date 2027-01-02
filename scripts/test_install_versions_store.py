#!/usr/bin/env python3
"""Tests for the revision store: retrieval, verification, cache reuse and offline use.

    python3 scripts/test_install_versions_store.py

A local bare repository stands in for the approved remote, reached through a
file:// URL; nothing touches the network. Every test uses a disposable HOME.
"""

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import install_bootstrap as ib  # noqa: E402
import install_state  # noqa: E402
import install_versions as iv  # noqa: E402
from install_state import Manifest, VersionRecord  # noqa: E402

MISSING_SHA = "0" * 39 + "1"
DIGEST = "sha256:" + "0" * 64


def git(cwd: Path, *args: str) -> str:
    environ = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    environ.update({"GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com",
                    "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.com"})
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True,
                          env=environ).stdout.strip()


class Store(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self._cleanup, scratch)
        self.root = Path(os.path.realpath(scratch.name))
        home = self.root / "home"
        home.mkdir()
        self.paths = install_state.resolve_paths({"HOME": str(home)})

        self.remote = self.root / "remote.git"
        git(self.root, "init", "--quiet", "--bare", "--initial-branch=main", str(self.remote))
        self.url = self.remote.as_uri()
        self.work = self.root / "work"
        git(self.root, "clone", "--quiet", self.url, str(self.work))
        git(self.work, "switch", "--quiet", "-c", "main")
        self.first = self.commit("first")
        self.second = self.commit("second")
        git(self.work, "push", "--quiet", "origin", "main")
        self.store = iv.RevisionStore(self.paths, self.url, approved=self.url)

    def _cleanup(self, scratch: tempfile.TemporaryDirectory) -> None:
        for directory, _, _ in os.walk(scratch.name):
            os.chmod(directory, 0o700)  # sealed versions are read-only
        scratch.cleanup()

    def commit(self, label: str) -> str:
        files = {
            "install-meta.json": json.dumps({"min_state_schema": 1, "max_state_schema": 1}),
            "scripts/agent-suite": "#!/bin/sh\n# agent-suite launcher\n",
            "scripts/install.py": "print('installer')\n",
            "skills/example/SKILL.md": f"---\nname: example\n---\n{label}\n",
            "docs/notes.md": "not exported\n",
        }
        for relative, content in files.items():
            path = self.work / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        git(self.work, "add", "--all")
        git(self.work, "commit", "--quiet", "-m", label)
        return git(self.work, "rev-parse", "HEAD")

    def push_fork_commit(self) -> str:
        """A commit the remote serves only through a non-default ref, as a host does for forks."""
        git(self.work, "switch", "--quiet", "-c", "fork", self.second)
        fork = self.commit("fork only")
        git(self.work, "push", "--quiet", "origin", "fork:refs/pull/1/head")
        git(self.work, "switch", "--quiet", "main")
        return fork

    # ------------------------------------------------------------ identity

    def test_an_unapproved_repository_is_rejected_before_anything_is_fetched(self) -> None:
        with self.assertRaises(iv.VersionError):
            iv.RevisionStore(self.paths, self.url)  # approved defaults to the GitHub URL
        self.assertFalse(self.paths.cache.exists())

    def test_the_default_approved_repository_is_the_github_url(self) -> None:
        self.assertEqual(iv.APPROVED_REPOSITORY, "https://github.com/crallen/agent-suite.git")

    # ------------------------------------------------------------ retrieval

    def test_a_commit_on_the_default_branch_materializes_with_upstream_provenance(self) -> None:
        version = self.store.retrieve(self.first)
        self.assertEqual((version.sha, version.provenance), (self.first, "upstream"))
        self.assertEqual(version.path, self.paths.version(self.first))
        self.assertIn("first", (version.path / "skills/example/SKILL.md").read_text())
        self.assertFalse((version.path / "docs").exists())
        self.assertEqual(ib.tree_digest(version.path), version.digest)
        self.assertEqual(os.stat(version.path).st_mode & 0o777, ib.SEALED_DIRECTORY)
        self.assertEqual([p.name for p in self.paths.versions.iterdir()], [self.first])  # no staging left

    def test_branches_and_tags_resolve_to_exact_commits(self) -> None:
        git(self.work, "tag", "-a", "-m", "release", "v1", self.first)
        git(self.work, "push", "--quiet", "origin", "v1")
        self.assertEqual(self.store.retrieve("main").sha, self.second)
        self.assertEqual(self.store.retrieve("v1").sha, self.first)

    def test_history_is_retained_in_the_cache(self) -> None:
        self.store.refresh()
        shallow = git(self.store.cache, "rev-parse", "--is-shallow-repository")
        self.assertEqual(shallow, "false")
        self.assertEqual(git(self.store.cache, "cat-file", "-t", self.first), "commit")

    def test_an_unknown_commit_is_unavailable(self) -> None:
        with self.assertRaises(iv.RevisionUnavailable):
            self.store.retrieve(MISSING_SHA)
        self.assertFalse(self.paths.versions.exists())

    def test_an_unknown_branch_is_unavailable(self) -> None:
        with self.assertRaises(iv.RevisionUnavailable):
            self.store.retrieve("no-such-branch")

    def test_an_unreachable_repository_is_unavailable(self) -> None:
        shutil.rmtree(self.remote)
        with self.assertRaises(iv.RevisionUnavailable):
            self.store.retrieve(self.first)

    def test_a_revision_resolving_elsewhere_than_expected_is_rejected(self) -> None:
        with self.assertRaises(iv.RevisionRejected):
            self.store.retrieve("main", expected=self.first)
        self.assertFalse(self.paths.versions.exists())

    def test_an_object_id_that_is_not_the_commit_itself_is_rejected(self) -> None:
        git(self.work, "tag", "-a", "-m", "release", "v1", self.first)
        git(self.work, "push", "--quiet", "origin", "v1")
        tag_object = git(self.work, "rev-parse", "v1")
        self.assertNotEqual(tag_object, self.first)
        with self.assertRaises(iv.RevisionRejected):
            self.store.retrieve(tag_object)

    def test_a_fork_only_commit_is_rejected_before_materialization(self) -> None:
        fork = self.push_fork_commit()
        with self.assertRaises(iv.RevisionRejected):
            self.store.retrieve(fork)
        self.assertFalse(self.paths.versions.exists())

    def test_ancestry_uses_the_freshly_fetched_default_branch(self) -> None:
        stale = self.store.refresh()
        third = self.commit("third")
        git(self.work, "push", "--quiet", "origin", "main")
        with self.assertRaises(iv.RevisionRejected):
            self.store.retrieve(third, upstream=stale)
        self.assertEqual(self.store.retrieve(third).sha, third)

    def test_an_invalid_revision_name_is_refused_without_fetching(self) -> None:
        for name in ("--upload-pack=touch x", "a..b", "HEAD~1"):
            with self.subTest(name=name), self.assertRaises(iv.VersionError):
                self.store.retrieve(name)

    # ------------------------------------------------------------ a hostile cache

    def fork_in_cache(self) -> tuple[str, str]:
        """A fork-only commit fetched into the cache beside the upstream tip, as an attacker could plant it."""
        fork = self.push_fork_commit()
        tip = self.store.refresh().sha
        git(self.root, "--git-dir", str(self.store.cache), "fetch", "--quiet", self.url, "refs/pull/1/head")
        return fork, tip

    def test_a_planted_replace_ref_does_not_make_a_fork_commit_an_ancestor(self) -> None:
        fork, tip = self.fork_in_cache()
        git(self.root, "--git-dir", str(self.store.cache), "replace", "--graft", tip, fork)
        with self.assertRaises(iv.RevisionRejected):
            self.store.retrieve(fork)

    def test_planted_grafts_do_not_make_a_fork_commit_an_ancestor(self) -> None:
        fork, tip = self.fork_in_cache()
        (self.store.cache / "info").mkdir(exist_ok=True)
        (self.store.cache / "info/grafts").write_text(f"{tip} {fork}\n")
        with self.assertRaises(iv.RevisionRejected):
            self.store.retrieve(fork)

    def test_cache_configuration_cannot_redirect_the_repository(self) -> None:
        fork = self.push_fork_commit()
        mirror = self.root / "mirror.git"
        git(self.root, "clone", "--quiet", "--mirror", self.url, str(mirror))
        git(mirror, "update-ref", "refs/heads/main", fork)
        self.store.refresh()
        git(self.store.cache, "config", f"url.{mirror.as_uri()}.insteadOf", self.url)
        with self.assertRaises(iv.RevisionRejected):
            self.store.retrieve(fork)

    def test_global_configuration_cannot_redirect_the_repository(self) -> None:
        fork = self.push_fork_commit()
        mirror = self.root / "mirror.git"
        git(self.root, "clone", "--quiet", "--mirror", self.url, str(mirror))
        git(mirror, "update-ref", "refs/heads/main", fork)
        home = self.root / "other-home"
        home.mkdir()
        (home / ".gitconfig").write_text(f'[url "{mirror.as_uri()}"]\n\tinsteadOf = {self.url}\n')
        with unittest.mock.patch.dict(os.environ, {"HOME": str(home), "XDG_CONFIG_HOME": str(home)}):
            with self.assertRaises(iv.RevisionRejected):
                self.store.retrieve(fork)

    def test_cache_hooks_never_run(self) -> None:
        self.store.refresh()
        hooks = self.root / "hooks"
        hooks.mkdir()
        marker = self.root / "hook-ran"
        hook = hooks / "reference-transaction"
        hook.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
        hook.chmod(0o755)
        git(self.store.cache, "config", "core.hooksPath", str(hooks))
        shutil.copy(hook, self.store.cache / "hooks/reference-transaction")
        self.commit("third")
        git(self.work, "push", "--quiet", "origin", "main")
        self.store.refresh()
        self.assertFalse(marker.exists())

    def test_a_cache_with_unexpected_configuration_or_alternates_is_rebuilt(self) -> None:
        self.store.refresh()
        git(self.store.cache, "config", "core.sshCommand", "touch /nonexistent")
        (self.store.cache / "objects/info/alternates").write_text(str(self.remote / "objects") + "\n")
        self.store.refresh()
        listing = git(self.store.cache, "config", "--file", str(self.store.cache / "config"), "--list")
        self.assertNotIn("sshcommand", listing.lower())
        self.assertFalse((self.store.cache / "objects/info/alternates").exists())

    def test_the_cache_is_created_only_below_safe_storage(self) -> None:
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        self.paths.cache.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(elsewhere, self.paths.cache)
        with self.assertRaises(ib.BootstrapError):
            self.store.refresh()
        self.assertEqual(list(elsewhere.iterdir()), [])

    # ------------------------------------------------------------ cache and reuse

    def test_a_retained_version_is_reused(self) -> None:
        first = self.store.retrieve(self.first)
        inode = os.stat(first.path).st_ino
        again = self.store.retrieve(self.first)
        self.assertEqual(again, first)
        self.assertEqual(os.stat(again.path).st_ino, inode)

    def test_the_cache_repository_is_reused(self) -> None:
        self.store.retrieve(self.first)
        marker = self.store.cache / "marker"
        marker.write_text("kept")
        self.store.retrieve(self.second)
        self.assertTrue(marker.exists())

    def test_the_cache_is_disposable(self) -> None:
        self.store.retrieve(self.first)
        ib.remove_tree(self.paths.cache)
        self.assertEqual(self.store.retrieve(self.second).sha, self.second)

    def test_a_damaged_cache_is_rebuilt(self) -> None:
        self.store.cache.mkdir(parents=True)
        (self.store.cache / "junk").write_text("not a repository")
        self.assertEqual(self.store.retrieve(self.first).sha, self.first)

    def test_a_changed_version_directory_is_not_reused(self) -> None:
        version = self.store.retrieve(self.first)
        os.chmod(version.path, 0o700)
        (version.path / "extra").write_text("tampered")
        with self.assertRaises(ib.BootstrapError):
            self.store.retrieve(self.first)

    # ------------------------------------------------------------ local exports and provenance

    def test_a_local_export_has_local_provenance_and_skips_ancestry(self) -> None:
        fork = self.push_fork_commit()
        git(self.work, "switch", "--quiet", "fork")
        version = self.store.export_local(self.work)
        self.assertEqual((version.sha, version.provenance), (fork, "local"))
        self.assertTrue(version.path.is_dir())

    def test_a_later_passing_check_upgrades_local_to_upstream(self) -> None:
        local = self.store.export_local(self.work)
        manifest = iv.record_provenance(Manifest(), local.sha, local.provenance, local.digest)
        self.assertEqual(manifest.versions[local.sha], VersionRecord("local", local.digest))
        verified = self.store.retrieve(local.sha)
        self.assertEqual(verified.digest, local.digest)
        manifest = iv.record_provenance(manifest, verified.sha, verified.provenance, verified.digest)
        self.assertEqual(manifest.versions[local.sha], VersionRecord("upstream", local.digest))

    def test_upstream_provenance_is_never_downgraded(self) -> None:
        manifest = Manifest(versions={self.first: VersionRecord("upstream", DIGEST)})
        self.assertIs(iv.record_provenance(manifest, self.first, "local", DIGEST), manifest)

    def test_a_different_digest_for_a_recorded_version_is_refused(self) -> None:
        manifest = Manifest(versions={self.first: VersionRecord("local", DIGEST)})
        with self.assertRaises(ValueError):
            iv.record_provenance(manifest, self.first, "upstream", "sha256:" + "1" * 64)

    def test_a_local_fork_export_fails_the_later_check(self) -> None:
        fork = self.push_fork_commit()
        git(self.work, "switch", "--quiet", "fork")
        self.store.export_local(self.work)
        with self.assertRaises(iv.RevisionRejected):
            self.store.retrieve(fork)

    # ------------------------------------------------------------ offline

    def test_offline_a_retained_version_is_accepted_on_its_recorded_provenance(self) -> None:
        upstream = self.store.retrieve(self.first)
        local = self.store.export_local(self.work)
        manifest = Manifest(versions={self.first: VersionRecord("upstream", upstream.digest),
                                      self.second: VersionRecord("local", local.digest)})
        shutil.rmtree(self.remote)
        ib.remove_tree(self.paths.cache)
        self.assertEqual(self.store.retained(manifest, self.first), upstream)
        self.assertEqual(self.store.retained(manifest, self.second), dataclasses.replace(local, provenance="local"))
        with self.assertRaises(iv.RevisionUnavailable):
            self.store.retrieve(self.first)

    def test_offline_an_unrecorded_or_missing_version_is_unavailable(self) -> None:
        self.store.retrieve(self.first)
        with self.assertRaises(iv.RevisionUnavailable):
            self.store.retained(Manifest(), self.first)
        manifest = Manifest(versions={self.second: VersionRecord("upstream", DIGEST)})
        with self.assertRaises(iv.RevisionUnavailable):
            self.store.retained(manifest, self.second)

    def test_offline_a_version_that_changed_since_it_was_recorded_is_rejected(self) -> None:
        version = self.store.retrieve(self.first)
        manifest = Manifest(versions={self.first: VersionRecord("upstream", version.digest)})
        os.chmod(version.path, 0o700)
        (version.path / "extra").write_text("tampered")
        with self.assertRaises(iv.RevisionRejected):
            self.store.retained(manifest, self.first)


if __name__ == "__main__":
    unittest.main()
