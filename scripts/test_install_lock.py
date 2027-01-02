#!/usr/bin/env python3
"""Tests for install_lock.py: pin validation and journaled, hash-guarded pin replacement.

    python3 scripts/test_install_lock.py

Transactions reuse the test_install_transaction sandbox; a crash is a
BaseException raised at a named stage, as there.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import install_lock as il  # noqa: E402
import install_transaction as it  # noqa: E402
from install_state import VersionRecord  # noqa: E402
from test_install_transaction import DIGEST, SHA_A, SHA_B, WRITER, Sandbox  # noqa: E402

SCRIPT = Path(__file__).resolve().parent / "install_lock.py"
REVISION_1 = "3f7c2a91d0b84e5f6a1c9d2e8b7f4a0c5e6d1b23"
REVISION_2 = "8e1d4c7b2a9f0e3d6c5b8a7f1e2d3c4b5a6f7e80"
REVISION_3 = "0c9b8a7f6e5d4c3b2a1f0e9d8c7b6a5f4e3d2c1b"


def pin_text(**fields) -> str:
    data = {"version": 1, "repository": il.APPROVED_REPOSITORY, "revision": REVISION_1, **fields}
    return json.dumps({k: v for k, v in data.items() if v is not ...}, indent=2) + "\n"


# ---------------------------------------------------------------- validation


class ParseTest(unittest.TestCase):
    def test_a_valid_pin_parses_and_serializes_canonically(self):
        pin = il.parse_pin(pin_text(), "index")
        self.assertEqual(pin, il.Pin(REVISION_1))
        self.assertEqual(pin.to_text(), pin_text())
        self.assertEqual(il.parse_pin(pin_text().encode()), pin)

    def test_invalid_pins_are_rejected_with_the_reason(self):
        cases = {
            "not json": ("{", "not valid JSON"),
            "array": ("[]", "JSON object"),
            "missing revision": (pin_text(revision=...), "missing revision"),
            "extra field": (pin_text(branch="main"), "unknown branch"),
            "duplicate field": ('{"version": 1, "version": 1, "repository": "%s", "revision": "%s"}'
                                % (il.APPROVED_REPOSITORY, REVISION_1), "repeats the field version"),
            "boolean version": (pin_text(version=True), "integer 1"),
            "float version": (pin_text(version=1.0), "integer 1"),
            "string version": (pin_text(version="1"), "integer 1"),
            "version 2": (pin_text(version=2), "integer 1"),
            "fork": (pin_text(repository="https://github.com/someone/agent-suite.git"), "repository must be"),
            "ssh url": (pin_text(repository="git@github.com:crallen/agent-suite.git"), "repository must be"),
            "local repository": (pin_text(repository="/home/user/agent-suite"), "repository must be"),
            "branch": (pin_text(revision="main"), "not a branch"),
            "short sha": (pin_text(revision=REVISION_1[:12]), "40-character"),
            "uppercase sha": (pin_text(revision=REVISION_1.upper()), "lowercase"),
            "local path": (pin_text(revision="/home/user/agent-suite"), "path"),
            "placeholder": (pin_text(revision="0" * 40), "placeholder"),
            "number": (pin_text(revision=12345), "40-character"),
        }
        for name, (text, reason) in cases.items():
            with self.subTest(name), self.assertRaises(il.PinError) as caught:
                il.parse_pin(text, "index")
            self.assertIn(reason, str(caught.exception))
            self.assertIn("index", str(caught.exception))
            self.assertEqual(caught.exception.exit_code, 1)

    def test_non_utf8_content_is_rejected(self):
        with self.assertRaisesRegex(il.PinError, "UTF-8"):
            il.parse_pin(b"\xff\xfe", "index")

    def test_a_pin_is_validated_when_constructed(self):
        with self.assertRaises(il.PinError):
            il.Pin("main")

    def test_the_approved_repository_matches_the_revision_store(self):
        import install_versions
        self.assertEqual(il.APPROVED_REPOSITORY, install_versions.APPROVED_REPOSITORY)


class ReadTest(unittest.TestCase):
    def setUp(self) -> None:
        import tempfile
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.lock = self.root / "agent-suite.lock"

    def test_a_pin_file_is_read(self):
        self.lock.write_text(pin_text())
        self.assertEqual(il.read_pin(self.lock).revision, REVISION_1)

    def test_a_missing_linked_or_directory_pin_is_rejected(self):
        with self.assertRaisesRegex(il.PinError, "cannot be read"):
            il.read_pin(self.lock)
        real = self.root / "real.lock"
        real.write_text(pin_text())
        self.lock.symlink_to(real)
        with self.assertRaisesRegex(il.PinError, "not a regular file"):
            il.read_pin(self.lock)
        self.lock.unlink()
        self.lock.mkdir()
        with self.assertRaisesRegex(il.PinError, "not a regular file"):
            il.read_pin(self.lock)

    def run_script(self, *args: str, stdin: str = "") -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-I", str(SCRIPT), *args], input=stdin.encode(),
                              capture_output=True, cwd=self.root, check=False)

    def test_the_offline_check_validates_a_staged_blob_or_a_file(self):
        self.assertEqual(self.run_script("validate", "-", stdin=pin_text()).returncode, 0)
        rejected = self.run_script("validate", "-", stdin=pin_text(revision="main"))
        self.assertEqual(rejected.returncode, 1)
        self.assertIn(b"revision", rejected.stderr)
        self.lock.write_text(pin_text())
        self.assertEqual(self.run_script("validate", str(self.lock)).returncode, 0)
        self.assertEqual(self.run_script().returncode, 2)

    def test_the_module_loads_alone_with_the_standard_library(self):
        probe = ("import sys; sys.path.insert(0, sys.argv[1]); import install_lock; "
                 "print(sorted(m for m in sys.modules if m.startswith('install')))")
        result = subprocess.run([sys.executable, "-I", "-c", probe, str(SCRIPT.parent)],
                                capture_output=True, text=True, check=True)
        self.assertEqual(result.stdout.strip(), "['install_lock']")


class TrustTest(unittest.TestCase):
    def test_only_upstream_provenance_may_be_pinned(self):
        il.require_trusted(REVISION_1, "upstream")
        for provenance in ("local", None):
            with self.subTest(provenance), self.assertRaises(il.PinUntrusted) as caught:
                il.require_trusted(REVISION_1, provenance)
            self.assertIn("ancestry" if provenance else "no recorded provenance", str(caught.exception))


# ---------------------------------------------------------------- journaled change


class PinSandbox(Sandbox):
    def setUp(self) -> None:
        super().setUp()
        self.dotfiles = self.root / "dotfiles"
        self.dotfiles.mkdir()
        self.lock = self.dotfiles / "agent-suite.lock"
        self.lock.write_text(pin_text())
        self.lock.chmod(0o640)

    def run_pin_tx(self, revision=SHA_B, pin=REVISION_2, verifiers=(), before_apply=None):
        change = il.plan_change(self.lock, il.Pin(pin))
        with it.session(self.paths, WRITER) as tx:
            plan = self.plan(tx.manifest, revision=revision)
            if before_apply:
                before_apply()
            versions = {sha: VersionRecord("upstream", DIGEST) for sha in (SHA_A, SHA_B)}
            return tx.apply(plan, new_versions=versions, verifiers=verifiers, pin=change)

    def crash_pin_tx(self, stage: str, **kwargs) -> None:
        self.installed()
        self.crash_at(stage, lambda: self.run_pin_tx(**kwargs))

    def staged(self) -> list[Path]:
        return [p for p in self.dotfiles.iterdir() if p.name.endswith(".tmp")]

    def assertPin(self, revision: str) -> None:
        self.assertEqual(il.read_pin(self.lock).revision, revision)
        self.assertEqual(self.staged(), [])


class PlanChangeTest(PinSandbox):
    def test_an_unchanged_pin_needs_no_change(self):
        self.assertIsNone(il.plan_change(self.lock, il.Pin(REVISION_1)))

    def test_a_change_records_path_digests_and_prior_pin(self):
        change = il.plan_change(self.lock, il.Pin(REVISION_2))
        self.assertEqual(change.path, str(self.lock))
        self.assertEqual(change.before_text, pin_text())
        self.assertEqual(change.before_digest, il.digest(pin_text().encode()))
        self.assertEqual(change.after_text, il.Pin(REVISION_2).to_text())
        self.assertEqual(it.install_lock.PinRecord.from_json(change.to_json(), "t"),
                         il.PinRecord(**{**change.__dict__, "transaction": "t"}))

    def test_an_absent_lock_file_is_recorded_as_explicit_absence(self):
        self.lock.unlink()
        change = il.plan_change(self.lock, il.Pin(REVISION_2))
        self.assertEqual(change.to_json()["before"], {"digest": None, "text": None})

    def test_an_invalid_linked_or_relative_lock_file_is_refused(self):
        self.lock.write_text("{}")
        with self.assertRaises(il.PinError):
            il.plan_change(self.lock, il.Pin(REVISION_2))
        self.lock.unlink()
        (self.root / "elsewhere.lock").write_text(pin_text())
        self.lock.symlink_to(self.root / "elsewhere.lock")
        with self.assertRaisesRegex(il.PinError, "not a regular file"):
            il.plan_change(self.lock, il.Pin(REVISION_2))
        with self.assertRaisesRegex(il.PinError, "absolute"):
            il.plan_change(Path("agent-suite.lock"), il.Pin(REVISION_2))

    def test_the_path_is_recorded_through_a_linked_directory(self):
        alias = self.root / "alias"
        alias.symlink_to(self.dotfiles)
        self.assertEqual(il.plan_change(alias / "agent-suite.lock", il.Pin(REVISION_2)).path, str(self.lock))


class ApplyPinTest(PinSandbox):
    def test_the_pin_is_replaced_with_the_activation(self):
        self.installed()
        manifest = self.run_pin_tx()
        self.assertEqual(manifest.current, SHA_B)
        self.assertPin(REVISION_2)
        self.assertEqual(stat.S_IMODE(self.lock.stat().st_mode), 0o640)
        self.assertNoJournal()

    def test_a_pin_change_alone_is_journaled_and_applied(self):
        self.installed()
        self.run_pin_tx(revision=SHA_A)
        self.assertPin(REVISION_2)
        self.assertNoJournal()

    def test_an_absent_lock_file_is_created(self):
        self.installed()
        self.lock.unlink()
        self.run_pin_tx()
        self.assertPin(REVISION_2)

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory permissions")
    def test_a_failed_pin_write_rolls_back_the_activation(self):
        self.installed()
        before = self.world()
        self.dotfiles.chmod(0o500)
        self.addCleanup(self.dotfiles.chmod, 0o700)
        with self.assertRaises(it.TransactionAborted) as caught:
            self.run_pin_tx()
        self.assertIn("Permission denied", str(caught.exception))
        self.assertEqual(self.world(), before)
        self.assertPin(REVISION_1)
        self.assertNoJournal()

    def test_a_failed_verification_never_writes_the_pin(self):
        self.installed()
        with self.assertRaises(it.TransactionAborted):
            self.run_pin_tx(verifiers=(lambda: ["settings.json: differs"],))
        self.assertPin(REVISION_1)

    def test_a_pin_edited_after_planning_is_kept_and_the_transaction_aborts(self):
        self.installed()
        before = self.world()
        edit = lambda: self.lock.write_text(pin_text(revision=REVISION_3))  # noqa: E731
        with self.assertRaises(it.TransactionAborted) as caught:
            self.run_pin_tx(before_apply=edit)
        self.assertIn("changed since planning", str(caught.exception))
        self.assertPin(REVISION_3)
        self.assertEqual(self.world(), before)
        self.assertNoJournal()

    def test_a_lock_redirected_after_planning_is_never_followed(self):
        self.installed()
        target = self.root / "target.lock"
        target.write_text(pin_text())

        def redirect() -> None:
            self.lock.unlink()
            self.lock.symlink_to(target)

        with self.assertRaises(it.TransactionAborted):
            self.run_pin_tx(before_apply=redirect)
        self.assertEqual(target.read_text(), pin_text())
        self.assertTrue(self.lock.is_symlink())


class RecoverPinTest(PinSandbox):
    def test_every_interrupted_stage_restores_or_keeps_the_pin(self):
        self.installed()
        stages = self.stages(lambda: self.run_pin_tx())
        self.assertLess(stages.index("pin:before"), stages.index("pin:after"))
        self.assertLess(stages.index("pin:after"), stages.index("commit:before-manifest"))
        for stage in stages:
            with self.subTest(stage=stage):
                self.doCleanups()
                self.setUp()
                self.crash_pin_tx(stage)
                with it.session(self.paths, WRITER, lock_file=self.lock):
                    pass
                committed = stage in ("commit:after-manifest", "commit:after-journal")
                self.assertPin(REVISION_2 if committed else REVISION_1)
                self.assertNoJournal()

    def test_a_crash_after_creating_the_lock_file_removes_it(self):
        self.lock.unlink()
        self.crash_pin_tx("pin:after")
        self.assertEqual(it.recover(self.paths, WRITER, lock_file=self.lock), "restored")
        self.assertFalse(os.path.lexists(self.lock))

    def test_a_staged_pin_left_by_a_crash_is_discarded(self):
        self.crash_pin_tx("pin:before")  # a crash between staging and the rename leaves this behind
        transaction = json.loads(self.paths.journal.read_text())["transaction"]
        staged = self.dotfiles / f".agent-suite.lock.agent-suite-{transaction}.tmp"
        staged.write_text(il.Pin(REVISION_2).to_text())
        self.assertEqual(it.recover(self.paths, WRITER, lock_file=self.lock), "restored")
        self.assertPin(REVISION_1)

    def test_an_already_restored_pin_is_left_alone(self):
        self.crash_pin_tx("pin:after")
        self.lock.write_text(pin_text())  # the owner put it back by hand
        self.lock.chmod(0o600)
        self.assertEqual(it.recover(self.paths, WRITER, lock_file=self.lock), "restored")
        self.assertEqual(stat.S_IMODE(self.lock.stat().st_mode), 0o600)
        self.assertPin(REVISION_1)

    def conflicts(self):
        other = self.root / "other.lock"
        return {
            "user edit": lambda: self.lock.write_text(self.lock.read_text() + " "),
            "branch switch": lambda: self.lock.write_text(pin_text(revision=REVISION_3)),
            "removal": self.lock.unlink,
            "redirection": lambda: (other.write_text(il.Pin(REVISION_2).to_text()), self.lock.unlink(),
                                    self.lock.symlink_to(other)),
        }

    def test_an_external_change_after_the_crash_is_preserved_with_the_journal(self):
        for name in self.conflicts():
            with self.subTest(name):
                self.doCleanups()
                self.setUp()
                self.crash_pin_tx("pin:after")
                self.conflicts()[name]()
                after_change = (os.path.lexists(self.lock), os.path.islink(self.lock),
                                self.lock.read_bytes() if self.lock.exists() else None)
                with self.assertRaises(it.RecoveryError) as caught:
                    with it.session(self.paths, WRITER, lock_file=self.lock):
                        self.fail("a session must not start before recovery")
                self.assertEqual(caught.exception.exit_code, 4)
                self.assertIn(str(self.lock), caught.exception.affected)
                self.assertTrue(self.paths.journal.is_file())
                self.assertEqual((os.path.lexists(self.lock), os.path.islink(self.lock),
                                  self.lock.read_bytes() if self.lock.exists() else None), after_change)
                # The activation paths were still restored.
                self.assertEqual(os.readlink(self.paths.current), str(self.paths.version(SHA_A)))

    def test_a_redirected_directory_is_a_conflict(self):
        self.crash_pin_tx("pin:after")
        self.dotfiles.rename(self.root / "moved")
        (self.root / "decoy").mkdir()
        self.dotfiles.symlink_to(self.root / "decoy")
        (self.root / "decoy/agent-suite.lock").write_text(il.Pin(REVISION_2).to_text())
        with self.assertRaises(it.RecoveryError) as caught:
            it.recover(self.paths, WRITER, lock_file=self.lock)
        self.assertIn(str(self.lock), caught.exception.affected)
        self.assertEqual((self.root / "decoy/agent-suite.lock").read_text(), il.Pin(REVISION_2).to_text())

    def test_recovery_resumes_once_the_conflict_is_resolved_by_hand(self):
        self.crash_pin_tx("pin:after")
        self.lock.write_text(pin_text(revision=REVISION_3))
        with self.assertRaises(it.RecoveryError):
            it.recover(self.paths, WRITER, lock_file=self.lock)
        self.lock.write_text(pin_text())
        self.assertEqual(it.recover(self.paths, WRITER, lock_file=self.lock), "restored")
        self.assertNoJournal()

    def test_diagnostics_name_the_lock_file(self):
        self.crash_pin_tx("pin:after")
        self.assertIn(str(self.lock), it.pending_recovery(self.paths).affected)

    def test_a_tampered_pin_record_stops_recovery(self):
        self.crash_pin_tx("pin:after")
        journal = json.loads(self.paths.journal.read_text())
        journal["records"][-1]["before"]["text"] = pin_text(revision=REVISION_3)
        self.paths.journal.write_text(json.dumps(journal))
        with self.assertRaisesRegex(it.RecoveryError, "digest does not match"):
            it.recover(self.paths, WRITER, lock_file=self.lock)
        self.assertPin(REVISION_2)


if __name__ == "__main__":
    unittest.main()
