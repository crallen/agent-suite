#!/usr/bin/env python3
"""End-to-end tests of complete installs through the real entry point.

    python3 scripts/test_install_integration.py

Every test runs `python3 scripts/install.py ...` from a disposable clone of
this repository, with the installer under test committed there, or the
installed `agent-suite` launcher, as a subprocess. HOME and the XDG roots
are disposable, and PATH holds only Git and Python, so no model CLI is
reachable. Expected link membership comes from the clone's Git tree, not
from the adapters that compute it.

Interruptions are injected through a `sitecustomize` module in a disposable
virtual environment's site-packages, since installed versions run with
`-E -s` and ignore PYTHONPATH: it replaces `install_transaction._checkpoint`
in the installed version's interpreter, then either kills the process at
the named stage, the way a crash or power loss would, or raises an I/O
error there.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import install_state  # noqa: E402
from test_install_bootstrap import Template  # noqa: E402
from test_install_bootstrap import git as _git  # noqa: E402

MODEL_CLIS = ("claude", "codex", "gemini", "antigravity")
KILLED = 137
PERSONAL = b"synthetic personal content 0123\n"

# Test-only interpreter hooks, installed as `sitecustomize` in a throwaway virtual
# environment (`CrashInterpreter`). AGENT_SUITE_TEST_FAIL_AT fails one transaction
# stage; AGENT_SUITE_TEST_UPSTREAM points the revision store at a local repository,
# since the installer reads no user Git configuration that could redirect it.
HOOK_PREAMBLE = textwrap.dedent('''\
    """Test-only: fail one installer stage, or point the revision store at a local upstream."""
    import errno
    import importlib.abc
    import importlib.machinery
    import os
    import sys

    STAGE = os.environ.get("AGENT_SUITE_TEST_FAIL_AT")
    MODE = os.environ.get("AGENT_SUITE_TEST_FAIL_MODE", "kill")
    UPSTREAM = os.environ.get("AGENT_SUITE_TEST_UPSTREAM")


    def fail(stage):
        if stage != STAGE:
            return
        if MODE == "kill":
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit(137)
        raise OSError(errno.EIO, "injected failure at " + stage)


    def patch_transaction(module):
        module._checkpoint = fail


    def patch_versions(module):
        if not UPSTREAM:
            return
        store = module.RevisionStore

        class RevisionStore(store):
            def __init__(self, paths, repository=UPSTREAM, *, approved=UPSTREAM):
                super().__init__(paths, repository, approved=approved)

        module.RevisionStore = RevisionStore
''')
HOOK_FINDER = textwrap.dedent('''\


    class Finder(importlib.abc.MetaPathFinder):
        def find_spec(self, name, path, target=None):
            patch = PATCHES.get(name)
            if patch is None:
                return None
            spec = importlib.machinery.PathFinder.find_spec(name, path)
            if spec is None:
                return None
            execute = spec.loader.exec_module

            def exec_module(module):
                execute(module)
                patch(module)

            spec.loader.exec_module = exec_module
            return spec


    if STAGE or UPSTREAM:
        sys.meta_path.insert(0, Finder())
''')
CRASH_HOOK = HOOK_PREAMBLE + textwrap.dedent('''\


    PATCHES = {"install_transaction": patch_transaction, "install_versions": patch_versions}
''') + HOOK_FINDER


def git(cwd: Path, *args: str) -> str:
    """Run Git as the bootstrap tests do, naming Git's own error when it fails."""
    try:
        return _git(cwd, *args)
    except subprocess.CalledProcessError as error:
        raise AssertionError(f"git {' '.join(args)} failed: {error.stderr}") from None


class CrashInterpreter:
    """Virtual environments whose site-packages hold a crash hook, one per hook, shared by every test.

    The installer runs every version with `-E -s`, so a hook on PYTHONPATH
    never reaches it; an interpreter first on PATH with the hook installed does.
    """

    directory: tempfile.TemporaryDirectory | None = None
    made: dict[str, Path] = {}

    @classmethod
    def get(cls, hook: str = CRASH_HOOK) -> Path:
        if cls.directory is None:
            cls.directory = tempfile.TemporaryDirectory()
        if hook not in cls.made:
            venv = Path(os.path.realpath(cls.directory.name)) / f"venv{len(cls.made)}"
            subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True)
            site = subprocess.run([str(venv / "bin/python3"), "-c", "import site; print(site.getsitepackages()[0])"],
                                  capture_output=True, text=True, check=True).stdout.strip()
            (Path(site) / "sitecustomize.py").write_text(hook)
            cls.made[hook] = venv / "bin"
        return cls.made[hook]


def tearDownModule() -> None:
    for holder in (Template, CrashInterpreter):
        if holder.directory is not None:
            holder.directory.cleanup()


def tree(root: Path) -> dict[str, tuple]:
    """Every path under `root` with its kind and, for files, exact bytes and mode."""
    found: dict[str, tuple] = {}
    if not os.path.lexists(root):
        return found
    for directory, names, files in os.walk(root):
        for name in names + files:
            path = Path(directory) / name
            status = os.lstat(path)
            key = str(path.relative_to(root))
            if stat.S_ISLNK(status.st_mode):
                found[key] = ("link", os.readlink(path))
            elif stat.S_ISDIR(status.st_mode):
                found[key] = ("dir", stat.S_IMODE(status.st_mode))
            else:
                found[key] = ("file", path.read_bytes(), stat.S_IMODE(status.st_mode))
    return found


def identity(path: Path) -> tuple[int, int, int]:
    """What any rewrite of a path changes: its inode, mtime and ctime."""
    status = os.lstat(path)
    return status.st_ino, status.st_mtime_ns, status.st_ctime_ns


class Installation(unittest.TestCase):
    """A disposable clone, home, XDG roots and a PATH with only Git and Python."""

    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self._cleanup, scratch)
        self.root = Path(os.path.realpath(scratch.name))
        self.home = self.root / "home"
        self.home.mkdir()
        self.checkout = self.root / "agent-suite"
        git(self.root, "clone", "--quiet", str(Template.get()), str(self.checkout))
        self.sha = git(self.checkout, "rev-parse", "HEAD")
        self.listing = git(self.checkout, "ls-tree", "-r", "--full-tree", "--name-only", "HEAD").splitlines()
        self.tools = self.root / "tools"
        self.tools.mkdir()
        os.symlink(shutil.which("git"), self.tools / "git")
        os.symlink(sys.executable, self.tools / "python3")
        self.environ = {
            "PATH": str(self.tools),
            "HOME": str(self.home),
            "XDG_DATA_HOME": str(self.root / "xdg/data"),
            "XDG_STATE_HOME": str(self.root / "xdg/state"),
            "XDG_CACHE_HOME": str(self.root / "xdg/cache"),
        }
        self.paths = install_state.resolve_paths(self.environ)

    def _cleanup(self, scratch: tempfile.TemporaryDirectory) -> None:
        for directory, _, _ in os.walk(self.root):
            if not os.path.islink(directory):
                os.chmod(directory, 0o700)
        scratch.cleanup()

    # ------------------------------------------------------------ running

    def run_script(self, script: Path, *argv: str, environ: dict | None = None) -> subprocess.CompletedProcess:
        environ = environ or self.environ
        python = shutil.which("python3", path=environ["PATH"]) or sys.executable
        return subprocess.run([python, str(script), *argv], env=environ,
                              cwd=self.root, capture_output=True, text=True, check=False)

    def bootstrap(self, *argv: str, environ: dict | None = None) -> subprocess.CompletedProcess:
        return self.run_script(self.checkout / "scripts/install.py", *argv, environ=environ)

    def launcher(self, *argv: str) -> subprocess.CompletedProcess:
        """Run the installed launcher as a user would: by its shebang, found through PATH."""
        environ = {**self.environ, "PATH": f"{self.paths.launcher.parent}:{self.environ['PATH']}"}
        return subprocess.run(["agent-suite", *argv], env=environ, cwd=self.root,
                              capture_output=True, text=True, check=False)

    def failing_at(self, stage: str, mode: str = "kill") -> dict:
        return {**self.environ, "PATH": f"{CrashInterpreter.get()}:{self.environ['PATH']}",
                "AGENT_SUITE_TEST_FAIL_AT": stage, "AGENT_SUITE_TEST_FAIL_MODE": mode}

    def report(self, result: subprocess.CompletedProcess) -> dict:
        data = json.loads(result.stdout)
        self.assertEqual(data["exit_code"], result.returncode)
        return data

    def assertExit(self, expected: int, result: subprocess.CompletedProcess) -> None:
        self.assertEqual(result.returncode, expected, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}")

    def install(self, *argv: str) -> subprocess.CompletedProcess:
        result = self.bootstrap("install", *argv)
        self.assertExit(0, result)
        return result

    # ------------------------------------------------------------ expectations

    def commit_file(self, relative: str, content: str) -> str:
        path = self.checkout / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        git(self.checkout, "add", "--", relative)
        git(self.checkout, "commit", "--quiet", "-m", f"test: add {relative}")
        return git(self.checkout, "rev-parse", "HEAD")

    def expected_links(self, harness: str, revision: str = "HEAD") -> dict[Path, str]:
        """Destination -> path inside the suite tree, read from the clone's Git tree at `revision`."""
        listing = git(self.checkout, "ls-tree", "-r", "--full-tree", "--name-only", revision).splitlines() \
            if self.checkout.exists() else self.listing
        claude, codex, gemini = self.home / ".claude", self.home / ".codex", self.home / ".gemini/config"
        if harness == "claude":
            links = {claude / "CLAUDE.md": "platforms/claude/CLAUDE.md"}
            for path in listing:
                parts = path.split("/")
                if len(parts) == 3 and parts[0] == "skills" and parts[2] == "SKILL.md" \
                        and parts[1] not in ("synced", ".trash"):
                    links[claude / "skills" / parts[1]] = f"skills/{parts[1]}"
                if len(parts) == 4 and parts[:3] == ["platforms", "claude", "agents"] and path.endswith(".md"):
                    links[claude / "agents" / parts[3]] = path
            return links
        if harness == "codex":
            links = {codex / "AGENTS.md": "platforms/codex/AGENTS.md"}
            for path in listing:
                parts = path.split("/")
                if len(parts) == 4 and parts[:3] == ["platforms", "codex", "skills"]:
                    links[codex / "skills" / parts[3]] = path
            return links
        return {gemini / name: f"platforms/antigravity/{name}"
                for name in ("AGENTS.md", "hooks", "hooks.json", "skills")}

    def suite_links(self) -> list[Path]:
        """Every link under the harness directories that points into installer storage."""
        found = []
        for base in (".claude", ".codex", ".gemini"):
            for directory, names, files in os.walk(self.home / base):
                for name in names + files:
                    path = Path(directory) / name
                    if path.is_symlink() and os.readlink(path).startswith(str(self.paths.data)):
                        found.append(path)
        return sorted(found)

    def managed_identities(self) -> dict[str, tuple]:
        found = {str(p): identity(p) for p in self.suite_links()}
        for path in (self.paths.current, self.paths.cli, self.paths.launcher, self.paths.manifest,
                     *(self.paths.active_link(h) for h in install_state.HARNESSES)):
            if os.path.lexists(path):
                found[str(path)] = identity(path)
        return found

    def assertLinked(self, harness: str, sha: str) -> None:
        """Each expected link has its literal activation path and resolves into version `sha`."""
        version = self.paths.version(sha)
        active = self.paths.active_link(harness)
        self.assertEqual(os.readlink(active), str(self.paths.current))
        self.assertEqual(os.readlink(self.paths.current), str(version))
        expected = self.expected_links(harness, sha)
        self.assertTrue(expected)
        for destination, relative in expected.items():
            with self.subTest(destination=str(destination)):
                self.assertEqual(os.readlink(destination), str(active / relative))
                resolved = Path(os.path.realpath(destination))
                self.assertTrue(resolved.is_relative_to(version), resolved)
                self.assertTrue(resolved.exists())
        present = {p for p in self.suite_links() if os.readlink(p).startswith(str(active) + "/")}
        self.assertEqual(present, set(expected))

    def assertNotLinked(self, harness: str) -> None:
        active = str(self.paths.active_link(harness)) + "/"
        self.assertEqual([p for p in self.suite_links() if os.readlink(p).startswith(active)], [])
        self.assertFalse(os.path.lexists(self.paths.active_link(harness)))


# ---------------------------------------------------------------- tests


class FreshInstallTest(Installation):
    def test_a_fresh_install_links_every_harness_through_its_activation_path(self):
        self.install()

        for harness in install_state.HARNESSES:
            self.assertLinked(harness, self.sha)
        codex_skill = self.home / ".codex/skills/architecture"
        self.assertEqual(os.path.realpath(codex_skill), str(self.paths.version(self.sha) / "skills/architecture"))
        for directory in (".claude", ".claude/skills", ".claude/agents", ".codex", ".codex/skills",
                          ".gemini", ".gemini/config"):
            self.assertTrue(stat.S_ISDIR(os.lstat(self.home / directory).st_mode), directory)
        self.assertEqual(os.readlink(self.paths.cli), str(self.paths.version(self.sha)))
        self.assertTrue(self.paths.data.is_relative_to(self.root / "xdg/data"))
        self.assertTrue(self.paths.manifest.is_relative_to(self.root / "xdg/state"))
        self.assertFalse(os.path.lexists(self.home / ".local/share"))
        self.assertFalse(os.path.lexists(self.paths.journal))
        self.assertExit(0, self.launcher("check"))

    def test_the_manifest_records_each_links_literal_and_resolved_target(self):
        self.install()

        manifest = json.loads(self.paths.manifest.read_text())
        links = [e for e in manifest["entries"] if e["link_target"] is not None]
        expected = {}
        for harness in install_state.HARNESSES:
            expected.update({str(d): (harness, r) for d, r in self.expected_links(harness).items()})
        self.assertEqual({e["destination"] for e in links}, set(expected))
        for entry in links:
            harness, relative = expected[entry["destination"]]
            self.assertEqual(entry["harness"], harness)
            self.assertEqual(entry["origin"], "created")
            self.assertEqual(entry["source"], {"kind": "revision", "value": self.sha})
            self.assertEqual(entry["link_target"], str(self.paths.active_link(harness) / relative))
            resolved = os.path.realpath(entry["destination"])
            self.assertTrue(Path(resolved).is_relative_to(self.paths.version(self.sha)), resolved)
            self.assertEqual(entry["resolved_target"],
                             str(self.paths.version(self.sha) / relative))
            self.assertEqual(os.path.realpath(entry["resolved_target"]), resolved)

    def test_claude_writes_to_its_real_skill_and_agent_directories_stay_out_of_the_version(self):
        self.install()
        before = tree(self.paths.version(self.sha))

        (self.home / ".claude/skills/synced/notes").mkdir(parents=True)
        (self.home / ".claude/skills/synced/notes/SKILL.md").write_bytes(PERSONAL)
        (self.home / ".claude/agents/mine.md").write_bytes(PERSONAL)

        self.assertEqual(tree(self.paths.version(self.sha)), before)
        self.assertExit(0, self.launcher("check"))


class PartialInstallTest(Installation):
    def test_one_selected_harness_installs_alone(self):
        self.install("--harness", "codex")

        self.assertLinked("codex", self.sha)
        for absent in (".claude", ".gemini"):
            self.assertFalse(os.path.lexists(self.home / absent), absent)
        self.assertNotLinked("claude")
        self.assertNotLinked("antigravity")
        status = self.report(self.launcher("status", "--json"))
        self.assertEqual({h: r["mode"] for h, r in status["health"].items()},
                         {"claude": "uninstalled", "codex": "stable", "antigravity": "uninstalled"})
        self.assertExit(0, self.launcher("check"))
        self.assertExit(1, self.launcher("check", "--harness", "claude"))

    def test_adding_a_harness_later_leaves_the_installed_one_untouched(self):
        self.install("--harness", "codex")
        codex = {str(p): identity(p) for p in self.suite_links()}

        self.install("--harness", "claude", "--harness", "antigravity")

        for harness in install_state.HARNESSES:
            self.assertLinked(harness, self.sha)
        self.assertEqual({p: identity(Path(p)) for p in codex}, codex)


class ConflictTest(Installation):
    def assertBlocked(self, result: subprocess.CompletedProcess, kind: str, path: Path) -> None:
        self.assertExit(1, result)
        conflicts = self.report(result)["conflicts"]
        self.assertIn((kind, str(path)), {(c["kind"], c["path"]) for c in conflicts})
        self.assertFalse(os.path.lexists(self.paths.manifest))
        self.assertFalse(os.path.lexists(self.paths.current))
        self.assertFalse(os.path.lexists(self.paths.journal))
        self.assertEqual(self.suite_links(), [])

    def test_a_real_file_at_a_required_path_blocks_and_is_kept(self):
        personal = self.home / ".codex/AGENTS.md"
        personal.parent.mkdir()
        personal.write_bytes(PERSONAL)

        self.assertBlocked(self.bootstrap("install", "--json"), "real-entry", personal)
        self.assertEqual(personal.read_bytes(), PERSONAL)
        self.assertFalse(os.path.lexists(self.home / ".claude"))

    def test_an_unknown_link_at_a_required_path_blocks_and_is_kept(self):
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        link = self.home / ".claude/skills/architecture"
        link.parent.mkdir(parents=True)
        os.symlink(elsewhere, link)

        self.assertBlocked(self.bootstrap("install", "--json"), "unknown-link", link)
        self.assertEqual(os.readlink(link), str(elsewhere))

    def test_a_redirected_ancestor_blocks_and_nothing_is_written_through_it(self):
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "kept").write_bytes(PERSONAL)
        os.chmod(elsewhere / "kept", 0o644)
        (self.home / ".codex").mkdir()
        os.symlink(elsewhere, self.home / ".codex/skills")

        self.assertBlocked(self.bootstrap("install", "--json", "--harness", "codex"),
                           "redirected-ancestor", self.home / ".codex/skills")
        self.assertEqual(tree(elsewhere), {"kept": ("file", PERSONAL, 0o644)})

    def test_a_conflict_in_one_harness_blocks_every_harness(self):
        (self.home / ".gemini/config").mkdir(parents=True)
        (self.home / ".gemini/config/hooks.json").write_bytes(PERSONAL)

        self.assertBlocked(self.bootstrap("install", "--json"), "real-entry",
                           self.home / ".gemini/config/hooks.json")
        self.assertFalse(os.path.lexists(self.home / ".codex"))

    def test_a_managed_link_redirected_by_hand_blocks_repair_and_is_kept(self):
        self.install()
        link = self.home / ".claude/skills/architecture"
        mine = self.root / "my-architecture"
        mine.mkdir()
        os.unlink(link)
        os.symlink(mine, link)

        result = self.launcher("repair", "--json")
        self.assertExit(1, result)
        self.assertIn(("redirected-link", str(link)),
                      {(c["kind"], c["path"]) for c in self.report(result)["conflicts"]})
        self.assertEqual(os.readlink(link), str(mine))
        self.assertExit(1, self.launcher("check"))


class UnmanagedContentTest(Installation):
    PERSONAL_FILES = (
        ".codex/skills/.system/bundled/SKILL.md",
        ".codex/skills/my-skill/SKILL.md",
        ".codex/config.toml",
        ".claude/skills/synced/shared/SKILL.md",
        ".claude/skills/.trash/old/SKILL.md",
        ".claude/skills/my-skill/SKILL.md",
        ".claude/agents/my-agent.md",
        ".claude/output-styles/terse.md",
        ".claude/settings.json",
        ".gemini/settings.json",
        ".gemini/oauth-ish-placeholder.json",
        ".gemini/config/my-notes.md",
    )

    def setUp(self) -> None:
        super().setUp()
        for relative in self.PERSONAL_FILES:
            path = self.home / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(PERSONAL + relative.encode())
        os.chmod(self.home / ".claude/settings.json", 0o600)
        os.symlink(self.home / ".claude/skills/my-skill", self.home / ".claude/skills/my-alias")
        self.personal = self.personal_tree()

    def personal_tree(self) -> dict[str, tuple]:
        """Everything under the harness directories except the suite's own links."""
        links = {str(p.relative_to(self.home)) for p in self.suite_links()}
        found = {}
        for base in (".claude", ".codex", ".gemini"):
            for key, value in tree(self.home / base).items():
                relative = f"{base}/{key}"
                if relative not in links:
                    found[relative] = value
        return found

    def test_personal_content_survives_install_repair_and_uninstall_byte_for_byte(self):
        self.install()
        for harness in install_state.HARNESSES:
            self.assertLinked(harness, self.sha)
        self.assertEqual(self.personal_tree(), self.personal)

        os.unlink(self.home / ".codex/skills/architecture")
        self.assertExit(0, self.launcher("repair"))
        self.assertEqual(self.personal_tree(), self.personal)

        for harness in install_state.HARNESSES:
            self.assertExit(0, self.launcher("uninstall", "--harness", harness))
            self.assertNotLinked(harness)
            self.assertEqual(self.personal_tree(), self.personal)
        self.assertEqual(self.suite_links(), [])

    def test_a_pre_existing_settings_file_is_never_changed(self):
        result = self.install("--json")

        report = self.report(result)
        claude = [s for s in report["settings"] if s["harness"] == "claude"]
        self.assertEqual(len(claude), 1)
        self.assertFalse(claude[0]["seeded"])
        self.assertTrue(claude[0]["remediation"])
        self.assertNotIn(PERSONAL.decode().strip(), result.stdout + result.stderr)
        settings = self.home / ".claude/settings.json"
        self.assertEqual(settings.read_bytes(), PERSONAL + b".claude/settings.json")
        self.assertExit(1, self.launcher("check", "--harness", "claude"))


class RepeatedRunTest(Installation):
    def test_a_second_install_changes_nothing(self):
        self.install()
        before = self.managed_identities()
        manifest = self.paths.manifest.read_bytes()

        report = self.report(self.install("--json"))

        self.assertEqual(report["actions"], [])
        self.assertEqual(report["conflicts"], [])
        self.assertEqual(self.managed_identities(), before)
        self.assertEqual(self.paths.manifest.read_bytes(), manifest)

    def test_repair_and_check_of_a_healthy_install_change_nothing(self):
        self.install()
        before = self.managed_identities()

        self.assertExit(0, self.launcher("repair"))
        self.assertExit(0, self.launcher("check"))
        self.assertExit(0, self.launcher("status"))

        self.assertEqual(self.managed_identities(), before)

    def test_installing_a_newer_commit_switches_current_and_reconciles_membership(self):
        self.install()
        newer = self.commit_file("skills/zz-integration/SKILL.md",
                                 "---\nname: zz-integration\ndescription: test skill\n---\nBody.\n")

        self.install()

        self.assertLinked("claude", newer)
        self.assertLinked("codex", newer)
        self.assertEqual(os.readlink(self.paths.cli), str(self.paths.version(newer)))
        self.assertTrue(self.paths.version(self.sha).is_dir())  # the previous version is retained
        history = json.loads(self.paths.manifest.read_text())["history"]
        self.assertEqual([h["revision"] for h in history], [self.sha, newer])


class UninstallTest(Installation):
    def test_uninstall_removes_only_the_selected_harness(self):
        self.install()
        others = {str(p): identity(p) for p in self.suite_links()
                  if not p.is_relative_to(self.home / ".codex")}

        self.assertExit(0, self.launcher("uninstall", "--harness", "codex"))

        self.assertNotLinked("codex")
        self.assertFalse(os.path.lexists(self.home / ".codex"))  # created by the suite and left empty
        self.assertEqual({p: identity(Path(p)) for p in others}, others)
        self.assertLinked("claude", self.sha)
        self.assertLinked("antigravity", self.sha)
        manifest = install_state.read_manifest(self.paths)
        self.assertEqual(set(manifest.harnesses), {"claude", "antigravity"})
        self.assertFalse(any(e.harness == "codex" for e in manifest.entries))
        self.assertExit(0, self.launcher("check"))

    def test_uninstall_keeps_an_entry_the_user_replaced(self):
        self.install()
        replaced = self.home / ".codex/skills/architecture"
        os.unlink(replaced)
        replaced.mkdir()
        (replaced / "SKILL.md").write_bytes(PERSONAL)
        os.chmod(replaced / "SKILL.md", 0o644)

        result = self.launcher("uninstall", "--harness", "codex", "--json")

        self.assertExit(0, result)
        released = [a for a in self.report(result)["actions"] if a["path"] == str(replaced)]
        self.assertEqual([(a["kind"], a["owned_after"]) for a in released], [("release", False)])
        self.assertEqual(tree(replaced), {"SKILL.md": ("file", PERSONAL, 0o644)})
        self.assertNotLinked("codex")
        self.assertNotIn("codex", install_state.read_manifest(self.paths).harnesses)

    def test_uninstalling_every_harness_leaves_no_suite_entry(self):
        self.install()

        result = self.launcher("uninstall", "--harness", "claude", "--harness", "codex",
                               "--harness", "antigravity")

        self.assertExit(0, result)
        self.assertEqual(self.suite_links(), [])
        self.assertEqual(install_state.read_manifest(self.paths).harnesses, {})
        self.assertTrue((self.home / ".claude/settings.json").is_file())  # settings belong to the user
        self.assertTrue(self.paths.launcher.is_file())  # the CLI stays to reinstall or prune
        self.assertExit(1, self.launcher("check"))


class RecoveryTest(Installation):
    STAGE = "apply:20:after"

    def crash(self, stage: str | None = None) -> None:
        result = self.bootstrap("install", environ=self.failing_at(stage or self.STAGE))
        self.assertExit(KILLED, result)
        self.assertTrue(self.paths.journal.is_file())

    def journal_paths(self) -> list[str]:
        return [r["path"] for r in json.loads(self.paths.journal.read_text())["records"]]

    def test_status_and_check_report_an_interrupted_install(self):
        self.crash()

        status = self.launcher("status", "--json")
        self.assertExit(0, status)
        pending = self.report(status)["pending_recovery"]
        self.assertEqual(pending["phase"], "applying")
        self.assertEqual(pending["writer"]["revision"], self.sha)
        self.assertEqual(len(pending["affected"]), 21)
        self.assertExit(1, self.launcher("check"))
        self.assertTrue(self.paths.journal.is_file())  # diagnostics never recover

    def test_the_next_install_recovers_and_completes_after_a_crash_before_or_after_a_change(self):
        for stage in ("apply:20:before", "apply:20:after", "commit:before-manifest"):
            with self.subTest(stage=stage):
                self.crash(stage)

                self.install()

                self.assertFalse(os.path.lexists(self.paths.journal))
                for harness in install_state.HARNESSES:
                    self.assertLinked(harness, self.sha)
                self.assertExit(0, self.launcher("check"))
                self.assertExit(0, self.launcher("uninstall", "--harness", "claude", "--harness", "codex",
                                                 "--harness", "antigravity"))

    def test_a_crash_after_the_manifest_commit_is_kept(self):
        self.crash("commit:after-manifest")
        manifest = self.paths.manifest.read_bytes()

        self.assertExit(0, self.launcher("repair"))

        self.assertFalse(os.path.lexists(self.paths.journal))
        self.assertEqual(self.paths.manifest.read_bytes(), manifest)
        self.assertExit(0, self.launcher("check"))

    def test_repair_through_the_launcher_restores_an_interrupted_first_install(self):
        self.crash()
        touched = self.journal_paths()

        result = self.launcher("repair")

        # Recovery comes first; the restored first install leaves nothing for repair to reconcile.
        self.assertExit(2, result)
        self.assertIn("no harness is installed", result.stderr)
        self.assertFalse(os.path.lexists(self.paths.journal))
        self.assertFalse([p for p in touched if os.path.lexists(p)])
        self.assertEqual(self.suite_links(), [])

    def test_install_through_the_launcher_recovers_an_interrupted_first_install(self):
        self.crash()

        result = self.launcher("install")

        # Nothing was ever committed, so after recovery the launcher's own version installs.
        self.assertExit(0, result)
        self.assertFalse(os.path.lexists(self.paths.journal))
        self.assertEqual(install_state.read_manifest(self.paths).current, self.sha)
        self.assertExit(0, self.launcher("check"))

    def test_a_user_edit_between_the_crash_and_recovery_is_preserved_with_the_journal(self):
        self.crash()
        edited = Path(self.journal_paths()[-1])
        self.assertTrue(edited.is_symlink())
        os.unlink(edited)
        edited.write_bytes(PERSONAL)
        journal = self.paths.journal.read_bytes()

        result = self.bootstrap("install")

        self.assertExit(4, result)
        self.assertIn(str(edited), result.stderr)
        self.assertEqual(edited.read_bytes(), PERSONAL)
        self.assertEqual(self.paths.journal.read_bytes(), journal)
        self.assertIsNotNone(self.report(self.launcher("status", "--json"))["pending_recovery"])


class AbsentModelCliTest(Installation):
    def test_every_command_works_without_any_model_cli_on_path(self):
        for name in MODEL_CLIS:
            self.assertIsNone(shutil.which(name, path=self.environ["PATH"]), name)

        self.install()
        self.assertExit(0, self.launcher("status"))
        self.assertExit(0, self.launcher("check"))
        self.assertExit(0, self.launcher("repair"))
        self.assertExit(0, self.launcher("uninstall", "--harness", "antigravity"))
        self.assertExit(0, self.bootstrap("install", "--harness", "antigravity"))
        self.assertExit(0, self.launcher("check"))


class WithoutCheckoutTest(Installation):
    def test_the_installation_is_managed_after_the_bootstrap_clone_is_deleted(self):
        self.install()
        shutil.rmtree(self.checkout)
        shutil.rmtree(self.paths.cache, ignore_errors=True)

        self.assertExit(0, self.launcher("check"))
        removed = self.home / ".claude/skills/architecture"
        os.unlink(removed)
        self.assertExit(1, self.launcher("check"))
        self.assertExit(0, self.launcher("repair"))
        self.assertLinked("claude", self.sha)
        self.assertExit(0, self.launcher("uninstall", "--harness", "codex"))
        self.assertNotLinked("codex")
        self.assertExit(0, self.launcher("install", "--harness", "codex"))
        self.assertLinked("codex", self.sha)
        self.assertExit(0, self.launcher("check"))


class ExitCodeTest(Installation):
    """Each exit code of the CLI contract, reached through the real entry points."""

    def test_0_for_a_successful_operation_and_a_healthy_installation(self):
        self.assertExit(0, self.bootstrap("install"))
        self.assertExit(0, self.launcher("check"))
        self.assertExit(0, self.bootstrap("status"))

    def test_1_for_drift_and_for_an_ownership_conflict(self):
        self.install()
        os.unlink(self.home / ".codex/AGENTS.md")
        self.assertExit(1, self.launcher("check"))
        (self.home / ".codex/AGENTS.md").write_bytes(PERSONAL)
        self.assertExit(1, self.launcher("repair"))
        self.assertEqual((self.home / ".codex/AGENTS.md").read_bytes(), PERSONAL)

    def test_2_for_invalid_arguments_and_a_missing_prerequisite(self):
        self.assertExit(2, self.bootstrap("install", "--harness", "nonexistent"))
        self.assertExit(2, self.bootstrap("install", "--revision", "no-such-revision"))
        self.assertExit(2, self.bootstrap("frobnicate"))
        self.assertExit(2, self.bootstrap("install", environ={**self.environ, "PATH": str(self.root / "empty")}))
        self.assertExit(2, self.bootstrap("install", environ={**self.environ, "HOME": "relative/home"}))
        self.assertFalse(os.path.lexists(self.paths.manifest))
        self.install()
        self.assertExit(2, self.launcher("uninstall"))

    def test_3_when_the_operation_fails_and_the_previous_installation_is_restored(self):
        self.install()
        before = self.managed_identities()
        manifest = self.paths.manifest.read_bytes()
        newer = self.commit_file("skills/zz-integration/SKILL.md",
                                 "---\nname: zz-integration\ndescription: test skill\n---\nBody.\n")

        result = self.bootstrap("install", environ=self.failing_at("apply:1:after", mode="raise"))

        self.assertExit(3, result)
        # Only the exported version is recorded, before its installer ran, so recovery could dispatch to it.
        restored = json.loads(self.paths.manifest.read_bytes())
        self.assertEqual(restored["versions"].pop(newer)["provenance"], "local")
        self.assertEqual(restored, json.loads(manifest))
        self.assertEqual(os.readlink(self.paths.current), str(self.paths.version(self.sha)))
        self.assertEqual(os.readlink(self.paths.cli), str(self.paths.version(self.sha)))
        self.assertFalse(os.path.lexists(self.home / ".claude/skills/zz-integration"))
        self.assertFalse(os.path.lexists(self.paths.journal))
        after = self.managed_identities()
        self.assertEqual(set(after), set(before))
        self.assertExit(0, self.launcher("check"))
        self.assertExit(0, self.bootstrap("install"))
        self.assertLinked("claude", newer)

    def test_4_when_recovery_needs_manual_intervention(self):
        self.install("--harness", "codex")
        result = self.bootstrap("install", "--harness", "claude", environ=self.failing_at("apply:3:after"))
        self.assertExit(KILLED, result)
        record = json.loads(self.paths.journal.read_text())["records"][-1]["path"]
        os.unlink(record)
        os.mkdir(record)

        self.assertExit(4, self.launcher("install"))
        self.assertExit(4, self.launcher("repair"))
        self.assertTrue(os.path.isdir(record))
        self.assertTrue(self.paths.journal.is_file())


if __name__ == "__main__":
    unittest.main()
