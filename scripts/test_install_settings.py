#!/usr/bin/env python3
"""Tests for install_settings.py: seed absent Claude settings, check present ones.

    python3 scripts/test_install_settings.py
"""

from __future__ import annotations

import json
import os
import signal
import stat
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import install_harnesses as ih  # noqa: E402
import install_settings as st  # noqa: E402

REPO = Path(__file__).resolve().parent.parent

GUARD = "jq -r . | grep -q tree && exit 2 || exit 0"
EXAMPLE = {
    "permissions": {"deny": ["Read(./.env)", "Read(**/*.pem)"], "defaultMode": "auto"},
    "hooks": {
        "PostToolUse": [
            {"matcher": "Write|Edit", "hooks": [{"type": "command", "command": GUARD}]},
        ],
    },
    "effortLevel": "high",
}
# A value that must never surface in a report, message or error.
PERSONAL = "personal-marker-7f3a"


def personal_settings(deny=("Read(./.env)", "Read(**/*.pem)"), hooks=None) -> dict:
    """Synthetic personal settings: the suite's requirements plus the user's own choices."""
    if hooks is None:
        hooks = {"PostToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": f"echo {PERSONAL}"}]},
            {"matcher": "Write|Edit", "hooks": [
                {"type": "command", "command": f"notify {PERSONAL}"},
                {"type": "command", "command": GUARD},
            ]},
        ]}
    return {
        "permissions": {"deny": [*deny, f"Read(~/{PERSONAL})"], "allow": ["Bash(ls)"]},
        "hooks": hooks,
        "model": PERSONAL,
        "env": {"PERSONAL_TOKEN_NAME": PERSONAL},
    }


class Sandbox(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.base = base
        self.suite = base / "suite"
        view = self.suite / "platforms/claude"
        view.mkdir(parents=True)
        (view / "settings.json.example").write_text(json.dumps(EXAMPLE, indent=2) + "\n")
        self.home = base / "home"
        (self.home / ".claude").mkdir(parents=True)
        self.destination = self.home / ".claude/settings.json"
        self.requirements = ih.SettingsRequirements(
            destination=self.destination,
            seed_source=view / "settings.json.example",
            required_deny=("Read(./.env)", "Read(**/*.pem)"),
            required_hooks=(ih.HookRequirement("PostToolUse", "Write|Edit", GUARD),),
        )

    def write_existing(self, text: str, mode: int = 0o644) -> bytes:
        self.destination.write_text(text)
        self.destination.chmod(mode)
        return self.destination.read_bytes()

    def assert_untouched(self, before: bytes, mode: int = 0o644) -> None:
        self.assertEqual(self.destination.read_bytes(), before)
        self.assertEqual(stat.S_IMODE(self.destination.lstat().st_mode), mode)
        self.assertEqual(sorted(p.name for p in self.destination.parent.iterdir()), ["settings.json"])

    def assert_private(self, report: st.SettingsReport) -> None:
        text = "\n".join([repr(report), *st.remediation(report)])
        self.assertNotIn(PERSONAL, text)


class SeedTest(Sandbox):
    def test_absent_settings_are_seeded_from_the_example_privately(self):
        report = st.ensure_settings(self.requirements)

        self.assertTrue(report.seeded)
        self.assertTrue(report.healthy)
        self.assertEqual(self.destination.read_bytes(), self.requirements.seed_source.read_bytes())
        self.assertEqual(stat.S_IMODE(self.destination.stat().st_mode), 0o600)
        self.assertEqual(sorted(p.name for p in self.destination.parent.iterdir()), ["settings.json"])

    def test_a_second_run_leaves_the_seeded_file_alone(self):
        st.ensure_settings(self.requirements)
        self.destination.write_text(json.dumps(personal_settings()))
        before = self.destination.read_bytes()

        report = st.ensure_settings(self.requirements)

        self.assertFalse(report.seeded)
        self.assertEqual(self.destination.read_bytes(), before)

    def test_missing_claude_directory_is_created_private(self):
        (self.home / ".claude").rmdir()
        st.ensure_settings(self.requirements)
        self.assertEqual(stat.S_IMODE((self.home / ".claude").stat().st_mode), 0o700)
        self.assertTrue(self.destination.is_file())

    def test_seeding_the_real_example_satisfies_the_requirements_derived_from_it(self):
        requirements = ih.describe("claude", suite_root=REPO, active_root=self.base / "active",
                                   home=self.home).settings
        report = st.ensure_settings(requirements)
        self.assertTrue(report.seeded)
        self.assertTrue(report.healthy, st.remediation(report))
        self.assertGreater(len(requirements.required_deny), 0)
        self.assertGreater(len(requirements.required_hooks), 0)


class PreservationTest(Sandbox):
    def test_complete_personal_settings_are_never_rewritten(self):
        before = self.write_existing(json.dumps(personal_settings()))
        report = st.ensure_settings(self.requirements)
        self.assertFalse(report.seeded)
        self.assertTrue(report.healthy)
        self.assertEqual(report.state, st.PRESENT)
        self.assert_untouched(before)
        self.assertEqual(st.remediation(report), [])

    def test_missing_deny_rule_is_reported_not_added(self):
        before = self.write_existing(json.dumps(personal_settings(deny=("Read(./.env)",))))
        report = st.ensure_settings(self.requirements)
        self.assertFalse(report.healthy)
        self.assertEqual(report.missing_deny, ("Read(**/*.pem)",))
        self.assertEqual(report.missing_hooks, ())
        self.assert_untouched(before)
        advice = "\n".join(st.remediation(report))
        self.assertIn("Read(**/*.pem)", advice)
        self.assertIn(str(self.requirements.seed_source), advice)
        self.assert_private(report)

    def test_hook_matched_under_a_different_matcher_is_missing(self):
        hooks = {"PostToolUse": [{"matcher": "Write", "hooks": [{"type": "command", "command": GUARD}]}]}
        before = self.write_existing(json.dumps(personal_settings(hooks=hooks)))
        report = st.ensure_settings(self.requirements)
        self.assertEqual(report.missing_hooks, self.requirements.required_hooks)
        advice = "\n".join(st.remediation(report))
        self.assertIn("PostToolUse", advice)
        self.assertIn("Write|Edit", advice)
        self.assert_untouched(before)
        self.assert_private(report)

    def test_hook_under_a_different_event_or_command_is_missing(self):
        for hooks in (
            {"PreToolUse": [{"matcher": "Write|Edit", "hooks": [{"type": "command", "command": GUARD}]}]},
            {"PostToolUse": [{"matcher": "Write|Edit", "hooks": [{"type": "command", "command": "exit 0"}]}]},
        ):
            with self.subTest(hooks=hooks):
                self.write_existing(json.dumps(personal_settings(hooks=hooks)))
                report = st.check_settings(self.requirements)
                self.assertEqual(report.missing_hooks, self.requirements.required_hooks)

    def test_settings_without_permissions_or_hooks_report_every_requirement(self):
        before = self.write_existing(json.dumps({"model": PERSONAL}))
        report = st.ensure_settings(self.requirements)
        self.assertEqual(report.missing_deny, self.requirements.required_deny)
        self.assertEqual(report.missing_hooks, self.requirements.required_hooks)
        self.assert_untouched(before)
        self.assert_private(report)

    def test_wrongly_shaped_sections_count_as_missing_without_rewrite(self):
        before = self.write_existing(json.dumps({"permissions": {"deny": PERSONAL},
                                                 "hooks": {"PostToolUse": PERSONAL}}))
        report = st.ensure_settings(self.requirements)
        self.assertEqual(report.state, st.PRESENT)
        self.assertEqual(report.missing_deny, self.requirements.required_deny)
        self.assertEqual(report.missing_hooks, self.requirements.required_hooks)
        self.assert_untouched(before)
        self.assert_private(report)

    def test_malformed_json_is_reported_and_never_rewritten(self):
        before = self.write_existing('{"model": "' + PERSONAL + '",', mode=0o600)
        report = st.ensure_settings(self.requirements)
        self.assertFalse(report.seeded)
        self.assertFalse(report.healthy)
        self.assertEqual(report.state, st.MALFORMED)
        self.assert_untouched(before, mode=0o600)
        self.assert_private(report)
        self.assertTrue(any("not valid JSON" in line for line in st.remediation(report)))

    def test_json_that_is_not_an_object_is_malformed(self):
        before = self.write_existing(json.dumps([PERSONAL]))
        report = st.ensure_settings(self.requirements)
        self.assertEqual(report.state, st.MALFORMED)
        self.assert_untouched(before)
        self.assert_private(report)

    def test_non_utf8_bytes_are_malformed(self):
        self.destination.write_bytes(b"\xff\xfe" + PERSONAL.encode())
        report = st.check_settings(self.requirements)
        self.assertEqual(report.state, st.MALFORMED)
        self.assert_private(report)

    def test_a_link_is_checked_through_and_never_replaced(self):
        package = self.base / "dotfiles/claude/.claude/settings.json"
        package.parent.mkdir(parents=True)
        package.write_text(json.dumps(personal_settings(deny=())))
        self.destination.symlink_to(package)

        report = st.ensure_settings(self.requirements)

        self.assertFalse(report.seeded)
        self.assertTrue(self.destination.is_symlink())
        self.assertEqual(os.readlink(self.destination), str(package))
        self.assertEqual(report.missing_deny, self.requirements.required_deny)
        self.assert_private(report)

    def test_a_dangling_link_is_unreadable_and_never_seeded_over(self):
        target = self.base / "gone/settings.json"
        self.destination.symlink_to(target)
        report = st.ensure_settings(self.requirements)
        self.assertFalse(report.seeded)
        self.assertEqual(report.state, st.UNREADABLE)
        self.assertTrue(self.destination.is_symlink())
        self.assertFalse(target.exists())

    def test_a_directory_at_the_destination_is_unreadable(self):
        self.destination.mkdir()
        report = st.ensure_settings(self.requirements)
        self.assertEqual(report.state, st.UNREADABLE)
        self.assertTrue(self.destination.is_dir())

    def test_a_fifo_at_the_destination_is_unreadable_without_blocking(self):
        os.mkfifo(self.destination)
        signal.signal(signal.SIGALRM, lambda *_: self.fail("reading the settings blocked"))
        signal.alarm(5)
        self.addCleanup(signal.alarm, 0)
        self.assertEqual(st.check_settings(self.requirements).state, st.UNREADABLE)
        self.assertEqual(st.ensure_settings(self.requirements).state, st.UNREADABLE)

    def test_an_oversized_settings_file_is_unreadable(self):
        self.destination.write_bytes(b" " * (st.MAX_SETTINGS_BYTES + 1) + b"{}")
        self.assertEqual(st.check_settings(self.requirements).state, st.UNREADABLE)


class CheckTest(Sandbox):
    def test_check_reports_absent_settings_without_seeding(self):
        report = st.check_settings(self.requirements)
        self.assertEqual(report.state, st.ABSENT)
        self.assertFalse(report.healthy)
        self.assertFalse(self.destination.exists())
        self.assertTrue(any("absent" in line for line in st.remediation(report)))

    def test_check_never_writes_to_a_present_file(self):
        before = self.write_existing(json.dumps(personal_settings(deny=())))
        report = st.check_settings(self.requirements)
        self.assertFalse(report.healthy)
        self.assert_untouched(before)


class PrivateWriteTest(Sandbox):
    def test_create_private_refuses_an_existing_file_and_leaves_it(self):
        before = self.write_existing(PERSONAL)
        with self.assertRaises(FileExistsError):
            st.create_private(self.destination, b"{}\n")
        self.assert_untouched(before)

    def test_create_private_refuses_a_dangling_link(self):
        target = self.base / "gone/settings.json"
        self.destination.symlink_to(target)
        with self.assertRaises(FileExistsError):
            st.create_private(self.destination, b"{}\n")
        self.assertFalse(target.exists())

    def test_replace_private_writes_mode_0600_and_leaves_no_staging_files(self):
        self.write_existing("{}", mode=0o644)
        st.replace_private(self.destination, b'{"a": 1}\n')
        self.assertEqual(self.destination.read_bytes(), b'{"a": 1}\n')
        self.assertEqual(stat.S_IMODE(self.destination.stat().st_mode), 0o600)
        self.assertEqual(sorted(p.name for p in self.destination.parent.iterdir()), ["settings.json"])

    def test_replace_private_replaces_a_link_rather_than_writing_through_it(self):
        package = self.base / "dotfiles/settings.json"
        package.parent.mkdir(parents=True)
        package.write_text(PERSONAL)
        self.destination.symlink_to(package)
        st.replace_private(self.destination, b"{}\n")
        self.assertFalse(self.destination.is_symlink())
        self.assertEqual(package.read_text(), PERSONAL)

    def test_digest_compares_contents_without_exposing_them(self):
        a = self.base / "a.json"
        b = self.base / "b.json"
        a.write_text(PERSONAL)
        b.write_text(PERSONAL)
        self.assertTrue(st.same_contents(a, b))
        b.write_text(PERSONAL + " ")
        self.assertFalse(st.same_contents(a, b))
        self.assertNotIn(PERSONAL, st.digest(a))
        self.assertEqual(len(st.digest(a)), 64)

    def test_errors_name_the_path_but_never_the_contents(self):
        with self.assertRaises(st.SettingsError) as raised:
            st.digest(self.base / "missing.json")
        self.assertIn("missing.json", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
