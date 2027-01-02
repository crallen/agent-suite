"""Tests for install_state: storage locations, the manifest, the operation lock and atomic writes.

    python3 scripts/test_install_state.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import install_state  # noqa: E402
from install_state import (  # noqa: E402
    Activation, Entry, HarnessRecord, IncompatibleStateError, LockHeldError, Manifest,
    PathConfigError, Source, StateError, VersionRecord,
)

SHA_A = "a" * 40
DIGEST = "sha256:" + "0" * 64
SHA_B = "0123456789abcdef0123456789abcdef01234567"
# Entries serialize sorted by destination: the Claude directory, then the Codex link.
DIRECTORY, SYMLINK = 0, 1


class IsolatedHome(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(os.path.realpath(scratch.name))
        self.home = self.root / "home"
        self.home.mkdir()
        self.paths = install_state.resolve_paths({"HOME": str(self.home)})


class ResolvePathsTest(IsolatedHome):
    def test_defaults_follow_the_xdg_base_directory_layout(self) -> None:
        paths = self.paths
        self.assertEqual(paths.launcher, self.home / ".local/bin/agent-suite")
        self.assertEqual(paths.version(SHA_A), self.home / ".local/share/agent-suite/versions" / SHA_A)
        self.assertEqual(paths.current, self.home / ".local/share/agent-suite/current")
        self.assertEqual(paths.cli, self.home / ".local/share/agent-suite/cli")
        self.assertEqual(paths.active_link("codex"), self.home / ".local/share/agent-suite/active/codex")
        self.assertEqual(paths.state, self.home / ".local/state/agent-suite")
        self.assertEqual(paths.manifest, self.home / ".local/state/agent-suite/manifest.json")
        self.assertEqual(paths.lock, self.home / ".local/state/agent-suite/lock")
        self.assertEqual(paths.journal, self.home / ".local/state/agent-suite/journal.json")
        self.assertEqual(paths.cache, self.home / ".cache/agent-suite")

    def test_absolute_xdg_variables_are_honored(self) -> None:
        paths = install_state.resolve_paths({
            "HOME": str(self.home),
            "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_STATE_HOME": str(self.root / "state"),
            "XDG_CACHE_HOME": str(self.root / "cache"),
        })
        self.assertEqual(paths.data, self.root / "data/agent-suite")
        self.assertEqual(paths.state, self.root / "state/agent-suite")
        self.assertEqual(paths.cache, self.root / "cache/agent-suite")
        self.assertEqual(paths.launcher, self.home / ".local/bin/agent-suite")

    def test_relative_or_empty_xdg_variables_fall_back_to_defaults(self) -> None:
        paths = install_state.resolve_paths({
            "HOME": str(self.home), "XDG_DATA_HOME": "relative/data", "XDG_STATE_HOME": "",
        })
        self.assertEqual(paths.data, self.home / ".local/share/agent-suite")
        self.assertEqual(paths.state, self.home / ".local/state/agent-suite")

    def test_symlinked_home_and_xdg_roots_are_canonicalized(self) -> None:
        (self.root / "real-state").mkdir()
        (self.root / "home-link").symlink_to(self.home)
        (self.root / "state-link").symlink_to(self.root / "real-state")
        paths = install_state.resolve_paths({
            "HOME": str(self.root / "home-link"), "XDG_STATE_HOME": str(self.root / "state-link"),
        })
        self.assertEqual(paths.home, self.home)
        self.assertEqual(paths.data_home, self.home / ".local/share")
        self.assertEqual(paths.state_home, self.root / "real-state")

    def test_missing_or_relative_home_is_a_configuration_error(self) -> None:
        for environ in ({}, {"HOME": ""}, {"HOME": "relative/home"}):
            with self.subTest(environ=environ), self.assertRaises(PathConfigError):
                install_state.resolve_paths(environ)

    def test_invalid_version_and_harness_names_are_refused(self) -> None:
        with self.assertRaises(ValueError):
            self.paths.version("main")
        with self.assertRaises(ValueError):
            self.paths.active_link("../claude")


def sample_manifest() -> Manifest:
    return Manifest(
        entries=(
            Entry(
                destination="/home/example/.codex/skills/architecture",
                harness="codex",
                entry_type="directory-link",
                link_target="/home/example/.local/share/agent-suite/active/codex/platforms/codex/skills/architecture",
                resolved_target=f"/home/example/.local/share/agent-suite/versions/{SHA_B}/skills/architecture",
                source=Source("revision", SHA_B),
                origin="created",
            ),
            Entry(
                destination="/home/example/.claude/skills",
                harness="claude",
                entry_type="directory",
                link_target=None,
                resolved_target=None,
                source=Source("development", "/home/example/projects/agent-suite"),
                origin="adopted",
            ),
        ),
        versions={SHA_A: VersionRecord("upstream", DIGEST), SHA_B: VersionRecord("local", DIGEST)},
        harnesses={
            "codex": HarnessRecord("stable"),
            "claude": HarnessRecord("development", "/home/example/projects/agent-suite"),
        },
        current=SHA_B,
        history=(
            Activation(SHA_A, "2026-12-31T10:00:00+00:00"),
            Activation(SHA_B, "2027-01-01T09:30:00+00:00"),
        ),
    )


class ManifestTest(IsolatedHome):
    def write_raw(self, text: str) -> None:
        self.paths.state.mkdir(parents=True, exist_ok=True)
        self.paths.manifest.write_text(text)

    def valid_document(self) -> dict:
        return install_state.manifest_to_json(sample_manifest())

    def test_a_missing_manifest_reads_as_none(self) -> None:
        self.assertIsNone(install_state.read_manifest(self.paths))

    def test_a_written_manifest_reads_back_unchanged(self) -> None:
        manifest = sample_manifest()
        install_state.write_manifest(self.paths, manifest)
        loaded = install_state.read_manifest(self.paths)
        self.assertEqual(loaded.versions, manifest.versions)
        self.assertEqual(loaded.harnesses, manifest.harnesses)
        self.assertEqual(set(loaded.entries), set(manifest.entries))
        self.assertEqual(loaded.current, SHA_B)
        self.assertEqual(loaded.history, manifest.history)

    def test_the_document_records_the_schema_version_and_is_deterministic(self) -> None:
        install_state.write_manifest(self.paths, sample_manifest())
        first = self.paths.manifest.read_bytes()
        self.assertEqual(json.loads(first)["schema_version"], 2)
        reordered = sample_manifest()
        reordered = Manifest(tuple(reversed(reordered.entries)), dict(reversed(list(reordered.versions.items()))),
                             reordered.harnesses, reordered.current, reordered.history)
        install_state.write_manifest(self.paths, reordered)
        self.assertEqual(self.paths.manifest.read_bytes(), first)

    def test_an_empty_manifest_round_trips(self) -> None:
        install_state.write_manifest(self.paths, install_state.empty_manifest())
        self.assertEqual(install_state.read_manifest(self.paths), install_state.empty_manifest())

    def test_unreadable_json_is_a_state_error(self) -> None:
        for text in ("", "{", "not json", "\udcff"):
            with self.subTest(text=text):
                self.paths.state.mkdir(parents=True, exist_ok=True)
                self.paths.manifest.write_bytes(text.encode("utf-8", "surrogateescape"))
                with self.assertRaises(StateError):
                    install_state.read_manifest(self.paths)

    def test_other_schema_versions_are_incompatible(self) -> None:
        for version in (0, 3, "2", 2.0, True, None):
            with self.subTest(version=version):
                document = self.valid_document()
                document["schema_version"] = version
                self.write_raw(json.dumps(document))
                with self.assertRaises(IncompatibleStateError) as raised:
                    install_state.read_manifest(self.paths)
                self.assertEqual(raised.exception.found, version)

    def test_a_schema_1_manifest_reads_with_unknown_digests(self) -> None:
        document = self.valid_document()
        document["schema_version"] = 1
        del document["promotion"]
        document["versions"][SHA_A] = {"provenance": "upstream"}  # as the first standalone installer wrote it
        self.write_raw(json.dumps(document))
        loaded = install_state.read_manifest(self.paths)
        self.assertEqual(loaded.versions[SHA_A], VersionRecord("upstream", None))
        self.assertEqual(loaded.versions[SHA_B], VersionRecord("local", DIGEST))
        self.assertEqual(install_state.state_schema(self.paths), 1)

    def test_schema_2_requires_every_digest_and_an_unknown_one_is_never_written(self) -> None:
        document = self.valid_document()
        document["versions"][SHA_A] = {"provenance": "upstream"}
        self.write_raw(json.dumps(document))
        with self.assertRaises(StateError):
            install_state.read_manifest(self.paths)
        unknown = Manifest(versions={SHA_A: VersionRecord("upstream", None)})
        with self.assertRaises(StateError):
            install_state.write_manifest(self.paths, unknown)

    def test_a_missing_schema_version_is_incompatible(self) -> None:
        document = self.valid_document()
        del document["schema_version"]
        self.write_raw(json.dumps(document))
        with self.assertRaises(IncompatibleStateError):
            install_state.read_manifest(self.paths)

    def test_malformed_documents_are_state_errors(self) -> None:
        def mutate(change):
            document = self.valid_document()
            change(document)
            return document

        cases = {
            "top level list": [],
            "unknown field": mutate(lambda d: d.update(extra=1)),
            "missing field": mutate(lambda d: d.pop("history")),
            "entries not a list": mutate(lambda d: d.update(entries={})),
            "relative destination": mutate(lambda d: d["entries"][SYMLINK].update(destination="skills/x")),
            "unnormalized destination": mutate(lambda d: d["entries"][SYMLINK].update(destination="/a/../b")),
            "duplicate destination": mutate(lambda d: d["entries"].append(dict(d["entries"][SYMLINK]))),
            "unknown harness": mutate(lambda d: d["entries"][SYMLINK].update(harness="vim")),
            "unknown entry type": mutate(lambda d: d["entries"][SYMLINK].update(entry_type="file")),
            "symlink without target": mutate(lambda d: d["entries"][SYMLINK].update(link_target=None)),
            "directory with target": mutate(lambda d: d["entries"][DIRECTORY].update(link_target="/x")),
            "unknown origin": mutate(lambda d: d["entries"][SYMLINK].update(origin="guessed")),
            "short revision": mutate(lambda d: d["entries"][SYMLINK]["source"].update(value="abc123")),
            "branch revision": mutate(lambda d: d["entries"][SYMLINK]["source"].update(value="main")),
            "relative development source": mutate(lambda d: d["entries"][DIRECTORY]["source"].update(value=".")),
            "uppercase version key": mutate(lambda d: d["versions"].update(
                {"A" * 40: {"provenance": "local", "digest": DIGEST}})),
            "unknown provenance": mutate(lambda d: d["versions"][SHA_A].update(provenance="trusted")),
            "version without digest": mutate(lambda d: d["versions"][SHA_A].pop("digest")),
            "malformed digest": mutate(lambda d: d["versions"][SHA_A].update(digest="sha256:abc")),
            "development without source": mutate(lambda d: d["harnesses"]["claude"].update(source=None)),
            "stable with source": mutate(lambda d: d["harnesses"]["codex"].update(source="/x")),
            "unknown mode": mutate(lambda d: d["harnesses"]["codex"].update(mode="uninstalled")),
            "current not retained": mutate(lambda d: d["versions"].pop(SHA_B)),
            "naive timestamp": mutate(lambda d: d["history"][0].update(activated_at="2027-01-01T00:00:00")),
            "history revision not a sha": mutate(lambda d: d["history"][0].update(revision=1)),
        }
        for name, document in cases.items():
            with self.subTest(name):
                self.write_raw(json.dumps(document))
                with self.assertRaises(StateError) as raised:
                    install_state.read_manifest(self.paths)
                self.assertNotIsInstance(raised.exception, IncompatibleStateError)
                self.assertIn(str(self.paths.manifest), str(raised.exception))

    def test_an_invalid_manifest_is_never_written(self) -> None:
        install_state.write_manifest(self.paths, sample_manifest())
        before = self.paths.manifest.read_bytes()
        broken = Manifest(current=SHA_A)  # current is not a retained version
        with self.assertRaises(StateError):
            install_state.write_manifest(self.paths, broken)
        self.assertEqual(self.paths.manifest.read_bytes(), before)


class AtomicWriteTest(IsolatedHome):
    def test_write_creates_private_state_and_leaves_no_temporary_files(self) -> None:
        target = self.paths.state / "example.json"
        install_state.atomic_write_json(target, {"value": 1})
        self.assertEqual(json.loads(target.read_text()), {"value": 1})
        self.assertEqual(os.listdir(self.paths.state), ["example.json"])
        self.assertEqual(self.paths.state.stat().st_mode & 0o777, 0o700)
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)

    def test_a_failed_rename_keeps_the_old_content_and_removes_the_temporary(self) -> None:
        target = self.paths.state / "example.json"
        install_state.atomic_write_json(target, {"value": 1})
        with mock.patch.object(install_state.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                install_state.atomic_write_json(target, {"value": 2})
        self.assertEqual(json.loads(target.read_text()), {"value": 1})
        self.assertEqual(os.listdir(self.paths.state), ["example.json"])

    def test_a_replacement_is_a_new_file_not_an_in_place_edit(self) -> None:
        target = self.paths.state / "example.json"
        install_state.atomic_write_json(target, {"value": 1})
        reader = target.open()
        self.addCleanup(reader.close)
        install_state.atomic_write_json(target, {"value": 2})
        self.assertEqual(json.loads(reader.read()), {"value": 1})
        self.assertEqual(json.loads(target.read_text()), {"value": 2})


class MakeDirectoriesTest(IsolatedHome):
    def test_missing_ancestors_are_created_as_real_directories(self):
        install_state.make_directories(self.paths, self.paths.versions)
        self.assertTrue(self.paths.versions.is_dir())
        self.assertFalse(os.path.islink(self.paths.data))

    def test_a_linked_ancestor_is_refused_and_nothing_is_created_through_it(self):
        outside = self.root / "outside"
        outside.mkdir()
        (self.home / ".local").mkdir()
        os.symlink(outside, self.home / ".local/share")
        with self.assertRaises(install_state.UnsafePathError):
            install_state.make_directories(self.paths, self.paths.versions)
        self.assertEqual(list(outside.iterdir()), [])


class OperationLockTest(IsolatedHome):
    def test_a_second_holder_is_refused_until_the_first_releases(self) -> None:
        with install_state.operation_lock(self.paths):
            with self.assertRaises(LockHeldError):
                with install_state.operation_lock(self.paths):
                    pass
        with install_state.operation_lock(self.paths):
            pass

    def test_another_process_is_refused_while_the_lock_is_held(self) -> None:
        script = (
            "import sys; sys.path.insert(0, sys.argv[1]); import install_state\n"
            "paths = install_state.resolve_paths({'HOME': sys.argv[2]})\n"
            "try:\n"
            "    with install_state.operation_lock(paths): sys.exit(0)\n"
            "except install_state.LockHeldError: sys.exit(3)\n"
        )
        command = [sys.executable, "-c", script, str(Path(__file__).resolve().parent), str(self.home)]
        with install_state.operation_lock(self.paths):
            self.assertEqual(subprocess.run(command).returncode, 3)
        self.assertEqual(subprocess.run(command).returncode, 0)

    def test_a_lock_file_left_by_a_crashed_holder_does_not_block(self) -> None:
        self.paths.state.mkdir(parents=True)
        self.paths.lock.write_text("999999\n")
        with install_state.operation_lock(self.paths):
            self.assertEqual(self.paths.lock.read_text(), f"{os.getpid()}\n")


if __name__ == "__main__":
    unittest.main()
