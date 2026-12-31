"""Codex CLI adapter for the shared eval runner."""

import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from eval_harness import (
    Action, BehaviorCase, Capabilities, Case, Configuration, Invocation, Options,
    RoutingCase, RunResult, ToolCall, UnsupportedAssertion,
)
from eval_mutations import FixtureMutations, watch_opens

CAPABILITIES = Capabilities(
    actions=frozenset({"shell", "file_read", "file_edit", "skill_load", "final_response"}),
    permissions=frozenset({"read-only", "workspace-write"}),
)


def _reads(command: str) -> list[Path]:
    """Only a plain cat of literal operands establishes reads in these streams."""
    try:
        words = shlex.split(command)
        if len(words) == 3 and Path(words[0]).name in {"zsh", "bash", "sh"} and words[1] in {"-lc", "-c"}:
            command = words[2]
            words = shlex.split(command)
    except ValueError:
        return []
    if not words or words[0] != "cat" or not re.fullmatch(r"""[\w./ '"-]+""", command):
        return []
    paths = [Path(word) for word in words[1:] if not word.startswith("-")]
    return [] if any(".." in path.parts for path in paths) else paths


class CodexParser:
    def __init__(self, case: Case, config: Configuration | None, fixture: Path | None):
        self.routing = isinstance(case, RoutingCase)
        self.skills = config.config / "skills" if config else Path("skills")
        self.installed = {p.name for p in self.skills.iterdir()} if config else None
        self.skill_prefixes = {}
        if self.installed:
            for name in self.installed:
                skill = self.skills / name / "SKILL.md"
                if name != ".system" and skill.is_file():
                    self.skill_prefixes[skill] = skill.read_text()[:256]
        self.targets = {}
        self.watches = {}
        if self.routing and self.installed and case.targets <= self.installed:
            self.targets["route"] = [self.skills / name / "SKILL.md" for name in case.targets]
        elif isinstance(case, BehaviorCase) and self.installed:
            for assertion in case.asserts:
                matcher = assertion.get("order", {}).get("first", "")
                kind, _, pattern = matcher.partition(":")
                if kind == "skill_load":
                    self.targets[matcher] = [p for p in self.skill_prefixes
                                             if re.search(pattern, p.parent.name)]
        self.warnings = set()
        self.fixture = fixture or Path("$FIXTURE")
        self.visible = set(CAPABILITIES.actions) - {"final_response"}
        self.gaps = {}
        self.actions = []
        self.calls = []
        self.routes = []
        self.sequence = 0
        self.tools = 0
        self.pending = {}
        self.final = ""
        self.stop = "eof"
        self.failure = ""
        self.mutations = None
        if fixture and isinstance(case, BehaviorCase):
            # The workspace sandbox creates these protected mount points on
            # demand. Monitor them from the start like any other subtree.
            if case.permissions == "workspace-write":
                for name in (".agents", ".aws", ".codex"):
                    (fixture / name).mkdir(exist_ok=True)
            self.mutations = FixtureMutations(fixture)

    def _path(self, path: Path) -> str:
        if path.is_relative_to(self.skills):
            return str(Path("skills") / path.relative_to(self.skills))
        if path.is_relative_to(self.fixture):
            return str(path.relative_to(self.fixture))
        return str(path)

    def _skill(self, path: Path) -> str | None:
        if path.name != "SKILL.md" or path.is_relative_to(self.skills / ".system"):
            return None
        name = path.parent.name
        if path.parent.parent == self.skills and (self.installed is None or name in self.installed):
            return name
        self.warnings.add(f"Read outside selected Codex skills: {path}")
        return None

    def _batched_reads(self, item: dict) -> list[Path]:
        # A compound command's exit code applies to its last part. Confirm
        # individual skill reads against the selected revision's output.
        cmd = item["command"]
        # The shell's HOME is the isolated home for this revision.
        roots = (str(self.skills), "~/.codex/skills", "$HOME/.codex/skills",
                 "${HOME}/.codex/skills")
        if "SKILL.md" not in cmd or not any(root in cmd for root in roots):
            return []
        output = item.get("aggregated_output") or ""
        matches = []
        for path, prefix in self.skill_prefixes.items():
            if path.parent.name in cmd and prefix.startswith("---\nname: ") and prefix in output:
                matches.append((output.index(prefix), path))
        return [path for _, path in sorted(matches)]

    def feed(self, line: str) -> bool:
        try:
            return self._event(json.loads(line))
        except (ValueError, KeyError, AttributeError, TypeError):
            self.failure = "Malformed Codex event"
            return False

    def _event(self, event: dict) -> bool:
        if event["type"] in {"turn.failed", "error"}:
            self.failure = event.get("error", event).get("message") or "Codex execution failed"
            return False
        if event["type"] == "turn.started" and self.targets and not self.watches and not self.sequence:
            # Ignore the CLI's startup scan. An open alone never proves a load.
            self.watches = {key: watch_opens(paths) for key, paths in self.targets.items()}
        if event["type"] == "item.started":
            item = event["item"]
            self.pending[item["id"]] = item["type"]
        if event["type"] == "turn.completed":
            self.stop = "result"
        if event["type"] != "item.completed":
            return False
        item = event["item"]
        native = item["type"]
        started = self.pending.pop(item["id"], None)
        if native in {"tool_call", "command_execution", "file_change"} and started != native:
            self.failure = "Unmatched Codex item completion"
            return False
        self.sequence += 1

        # Command output and patch contents can include private fixture data.
        arguments = {"command": item["command"]} if native == "command_execution" else {}

        def add(kind, subject):
            self.actions.append(Action(kind, subject, self.sequence, native, arguments))

        patch = set()
        if native == "agent_message" and item.get("phase") == "final_answer":
            self.visible.add("final_response")
            self.final = item["text"]
            add("final_response", self.final)
        elif native == "file_change" and item.get("status") == "completed":
            self.calls.append(ToolCall(native, arguments, None))
            for change in item["changes"]:
                path = self._path(Path(change["path"]))
                patch.add(path)
                add("file_edit", path)
        elif native == "command_execution":
            self.calls.append(ToolCall(native, arguments, None))
            add("shell", item["command"])
            paths = _reads(item["command"])
            if not paths:
                # Confirmed actions remain useful. Absence is provable only
                # before the first command that could hide a read or write.
                for kind in ("skill_load", "file_read", "file_edit"):
                    if kind == "file_edit" and self.mutations:
                        continue
                    self.gaps.setdefault(kind, self.sequence)
                    self.visible.discard(kind)
                paths = self._batched_reads(item)
            elif item.get("status") != "completed" or item.get("exit_code") != 0:
                paths = []
            for path in paths:
                add("file_read", self._path(path))
                if name := self._skill(path):
                    add("skill_load", name)
                    if self.tools < 3:
                        self.routes.append(name)
        if native in {"command_execution", "file_change"}:
            self._collect_edits(patch)
        # Direct shell tools have no enclosing exec item on some models.
        if native == "tool_call" or (native in {"command_execution", "file_change"}
                                     and "tool_call" not in self.pending.values()):
            self.tools += 1
            if self.routing and self.tools == 3 and not self.pending:
                self.stop = "window"
                return True
        return False

    def _collect_edits(self, patch: set[str]):
        if not self.mutations:
            return
        paths = self.mutations.drain()
        # CLI output can lag behind the filesystem. A patch missing from
        # this batch may have been partially attributed to an earlier item.
        if paths is None or not patch.issubset(paths):
            self.visible.discard("file_edit")
            self.gaps["file_edit"] = 0
            self.mutations.close()
            self.mutations = None
            return
        # A drain gives an upper bound on when writes occurred. Never infer
        # ordering among paths from the kernel's delivery order.
        for path in sorted(paths - patch):
            self.actions.append(Action("file_edit", path, self.sequence, "inotify"))

    def finish(self, exit_status: int | None, timed_out: bool) -> RunResult:
        self.sequence += 1
        self._collect_edits(set())
        if self.mutations:
            self.mutations.close()
        unopened = set()
        for key, watch in self.watches.items():
            if watch is not None:
                with watch:
                    if watch.read(4096) is None:
                        unopened.add(key)
        if "route" in unopened:
            unopened.remove("route")
            self.visible.add("skill_load")
            self.gaps.pop("skill_load", None)
        error = "none"
        if timed_out:
            error = "timeout"
        elif self.failure or self.pending or self.stop == "eof":
            error = "error"
            if not self.failure:
                self.failure = ("Unfinished Codex items: " + ", ".join(sorted(set(self.pending.values())))
                                if self.pending else "Incomplete Codex stream")
        elif self.stop == "result" and exit_status not in (0, None):
            error = "error"
        system = ()
        if self.installed is not None:
            system = tuple(sorted(p.parent.name for p in self.skills.glob(".system/*/SKILL.md")))
        capabilities = replace(CAPABILITIES, actions=frozenset(self.visible),
                               gaps=dict(self.gaps), unopened=frozenset(unopened))
        return RunResult(
            tool_calls=tuple(self.calls), routes=tuple(self.routes),
            final_text=self.failure or self.final, stop=self.stop, exit_status=exit_status,
            error_class=error, plugins=(), model="", actions=tuple(self.actions),
            capabilities=capabilities, system_skills=system,
            isolation_warnings=tuple(sorted(self.warnings)),
        )


class CodexHarness:
    name = "codex"
    capabilities = CAPABILITIES

    version = ""
    _flags = ("--json", "--ephemeral", "--strict-config", "--ignore-rules",
              "--no-subagents", "--no-read-memories", "--skip-git-repo-check")

    def __init__(self, login_home: Path | None = None):
        self.login_home = login_home

    def preflight(self, options: Options) -> None:
        if self.login_home is None and not options.auth.get("CODEX_API_KEY", "").strip():
            raise ValueError("Codex requires CODEX_API_KEY")
        if options.effort not in (None, "none", "minimal", "low", "medium", "high", "xhigh"):
            raise ValueError(f"Unsupported Codex effort: {options.effort}")
        with tempfile.TemporaryDirectory() as home:
            env = {"HOME": home, "CODEX_HOME": home, "PATH": os.environ["PATH"]}

            def probe(*args):
                return subprocess.check_output(["codex", *args], env=env, cwd=home,
                                               text=True, timeout=10, stderr=subprocess.PIPE)

            try:
                if self.login_home is not None:
                    (Path(home) / "auth.json").symlink_to(self.login_home / "auth.json")
                    status = subprocess.run(["codex", "login", "status"], cwd=home, env=env,
                                            text=True, timeout=10, stdout=subprocess.PIPE,
                                            stderr=subprocess.STDOUT)
                    if status.returncode or "Logged in using ChatGPT" not in status.stdout.splitlines():
                        raise ValueError("Run codex login with ChatGPT using file storage, "
                                         "or select --codex-auth api-key")
                self.version = probe("--version").strip()
                help_text = probe("exec", "--help")
            except (OSError, subprocess.SubprocessError) as exc:
                raise ValueError(f"Cannot run Codex CLI: {exc}") from exc
            for flag in (*self._flags, "--web-search", "--sandbox", "--model", "--effort"):
                if flag not in help_text.split():
                    raise ValueError(f"{self.version} lacks codex exec {flag}")

    @contextmanager
    def prepare(self, root: Path):
        root = root.resolve()
        platform = root / "platforms/codex"
        for path in (platform / "AGENTS.md", platform / "skills"):
            if path.resolve() != path:
                raise ValueError(f"Unexpected Codex configuration link: {path}")
        with tempfile.TemporaryDirectory(prefix="eval-codex-") as tmp:
            home = Path(tmp)
            # Codex refuses to install its helper aliases beneath TMPDIR.
            (home / "tmp").mkdir()
            config = home / ".codex"
            (config / "skills").mkdir(parents=True)
            shutil.copyfile(platform / "AGENTS.md", config / "AGENTS.md")
            for link in (platform / "skills").iterdir():
                source = root / "skills" / link.name
                if not link.is_symlink() or link.resolve() != source or not (source / "SKILL.md").is_file():
                    raise ValueError(f"Invalid Codex skill link: {link}")
                for child in source.rglob("*"):
                    if child.is_symlink() or child.name == ".env":
                        raise ValueError(f"Unsafe Codex skill content: {child}")
                shutil.copytree(source, config / "skills" / link.name)
            login_policy = 'forced_login_method = "chatgpt"' if self.login_home is not None else ""
            (config / "config.toml").write_text(f"""{login_policy}
approval_policy = "never"
allow_login_shell = false

[features]
shell_snapshot = false

[shell_environment_policy]
inherit = "none"
set = {{ PATH = {json.dumps(os.defpath)}, HOME = {json.dumps(str(home))}, PYTHONDONTWRITEBYTECODE = "1" }}

[sandbox_workspace_write]
exclude_slash_tmp = true
exclude_tmpdir_env_var = true
network_access = false
""")
            if self.login_home is not None:
                # Only the CLI opens its credential store. Keep personal settings out.
                (config / "auth.json").symlink_to(self.login_home / "auth.json")
            yield Configuration(root, config, home)

    def command(self, case: Case, config: Configuration, options: Options) -> Invocation:
        if case.permissions not in self.capabilities.permissions:
            raise UnsupportedAssertion(f"Codex cannot enforce {case.permissions}")
        if isinstance(case, BehaviorCase) and case.allowed_tools:
            raise UnsupportedAssertion("Codex cannot enforce a native tool allowlist")
        if case.fixture:
            for path in case.fixture.rglob("*"):
                if path.name in {".codex", ".agents", "AGENTS.md", "AGENTS.override.md"}:
                    raise UnsupportedAssertion(f"Fixture would load Codex configuration: {path}")
        argv = ["codex", "exec", *self._flags,
                "--web-search", "disabled", "--sandbox", case.permissions]
        if options.model:
            argv.extend(["--model", options.model])
        if options.effort:
            argv.extend(["--effort", options.effort])
        argv.extend(["--", case.prompt])
        env = {"TMPDIR": str(config.home / "tmp"), "HOME": str(config.home), "CODEX_HOME": str(config.config),
               "PATH": os.environ["PATH"]}
        if self.login_home is None:
            env["CODEX_API_KEY"] = options.auth["CODEX_API_KEY"]
        return Invocation(tuple(argv), env)

    def parser(self, case: Case, *, config: Configuration | None = None,
               fixture: Path | None = None) -> CodexParser:
        """Pass the run's config and scratch directory for live paths.

        Sanitized recordings use relative skills/ paths and a $FIXTURE marker.
        """
        return CodexParser(case, config, fixture)
