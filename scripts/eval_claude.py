"""Claude Code configuration, invocation and stream-json evidence for evals."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import tempfile
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from eval_harness import (
    Action, Capabilities, Case, Configuration, Invocation, Options, RoutingCase,
    RunResult, ToolCall, UnsupportedAssertion,
)
from eval_sandbox import check_sandbox, sandbox

AUTH_VARS = ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY")

# Builtin plugins the CLI enables by default. cc-plugin-plugin-authoring adds a
# model-invocable skill that would compete in routing; all of them are disabled
# so the model sees the suite under test and nothing else. They ship inside the
# CLI, so an upgrade can add one: the report's isolation warning names it.
BUILTIN_PLUGINS = (
    "cc-plugin-plugin-authoring@builtin",
    "cc-plugin-agents-md@builtin",
    "cc-plugin-telemetry@builtin",
    "cc-plugin-privacy@builtin",
    "cc-plugin-verbs@builtin",
    "cc-plugin-flag@builtin",
    "cc-plugin-flag-gate@builtin",
)

# The tool that spawns a subagent: `Task` in the init event's tool list,
# `Agent` in tool_use blocks.
AGENT_TOOLS = {"Agent", "Task"}

# Marks a slash command the CLI could not expand, such as a `!` shell line
# whose command the allowed tools do not cover. The run then ends without a
# model call and with a clean, empty result.
LOCAL_COMMAND_ERROR = "<local-command-stderr>"


def load_env(path: Path) -> dict[str, str]:
    """Read KEY=VALUE lines from a dotenv file; a missing file yields {}.

    Blank lines and `#` comments are skipped, whitespace around keys and
    values is dropped, and a value wrapped in matching single or double quotes
    is unquoted. No interpolation, no `export` prefix.
    """
    if not path.is_file():
        return {}
    pairs = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        pairs[key.strip()] = value
    return pairs


def resolve_auth(environ: Mapping[str, str], env_file: Path) -> dict[str, str] | None:
    """Pick the auth variable for the claude subprocesses, or None.

    A non-empty variable already in the environment wins; the dotenv file is
    read only when the environment has none.
    """
    return _auth(environ) or _auth(load_env(env_file))


def _auth(source: Mapping[str, str]) -> dict[str, str] | None:
    for name in AUTH_VARS:
        if source.get(name):
            return {name: source[name]}
    return None


def suite_skills(root: Path) -> list[str]:
    """Names of the skills whose SKILL.md git at `root` tracks or would add.

    Untracked skills count, since head is the working tree with its
    uncommitted edits; gitignored ones, skills/synced/ among them, are left
    out so both sides of a comparison see the same kind of suite.
    """
    paths = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard",
         "--", "skills/*/SKILL.md"], cwd=root, capture_output=True, text=True, check=True,
    ).stdout.splitlines()
    return sorted({Path(p).parent.name for p in paths})


def build_config(root: Path) -> Path:
    """Build a CLAUDE_CONFIG_DIR exposing the Claude Code suite at `root`.

    The directory is private (mode 0700) and holds links to the agents and
    index under platforms/claude/, to its commands when a base from before
    commands became skills still has them, one link per suite_skills() name,
    and settings.json from the example with the builtin plugins disabled.
    The caller removes it with remove_tree().
    """
    root = root.resolve()
    platform = root / "platforms" / "claude"
    names = suite_skills(root)
    for name in names:
        skill = root / "skills" / name / "SKILL.md"
        if skill.resolve() != skill or not skill.is_file():
            raise ValueError(f"Expected a suite skill in this revision at {skill}")
    config = Path(tempfile.mkdtemp(prefix="evals-cfg-"))
    try:
        config.chmod(0o700)
        for name in ("agents", "CLAUDE.md"):
            (config / name).symlink_to(platform / name)
        if (platform / "commands").is_dir():
            (config / "commands").symlink_to(platform / "commands")
        skills = config / "skills"
        skills.mkdir()
        for name in names:
            (skills / name).symlink_to(root / "skills" / name)
        settings = json.loads((platform / "settings.json.example").read_text())
        settings["enabledPlugins"] = {plugin: False for plugin in BUILTIN_PLUGINS}
        (config / "settings.json").write_text(json.dumps(settings, indent=2) + "\n")
    except BaseException:
        shutil.rmtree(config, ignore_errors=True)
        raise
    return config


def claude_command(
    prompt: str,
    *,
    allowed_tools: Sequence[str] = (),
    model: str | None = None,
    permission_mode: str = "acceptEdits",
    denied_tools: Sequence[str] = (),
) -> list[str]:
    """The argv for one eval run, ready for run_claude().

    prompt         the user message, a `/command args` line included
    allowed_tools  pre-approved tools (`--allowedTools`); anything else is
                   denied, since the run has no one to ask
    model          `--model`; None for the config's default

    The prompt sits right after `-p` and `--allowedTools` comes last, because
    that flag is variadic and would swallow a prompt placed after it.
    """
    cmd = [
        "claude", "-p", prompt,
        "--output-format", "stream-json", "--verbose", "--include-partial-messages",
        "--strict-mcp-config", "--permission-mode", permission_mode,
        "--setting-sources", "user", "--no-session-persistence",
    ]
    if model:
        cmd += ["--model", model]
    if denied_tools:
        cmd += ["--disallowedTools", *denied_tools]
    if allowed_tools:
        cmd += ["--allowedTools", *allowed_tools]
    return cmd


def child_env(
    config: Path, home: Path, auth: Mapping[str, str], parent: Mapping[str, str] = os.environ
) -> dict[str, str]:
    """Only inherit the executable search path and the selected credential."""
    env = {"PATH": parent["PATH"]} if "PATH" in parent else {}
    env["CLAUDE_CONFIG_DIR"] = str(config)
    env["HOME"] = str(home)
    env.update(_auth(auth) or {})
    return env


def assertion_env(
    config: Path, home: Path, parent: Mapping[str, str] = os.environ
) -> dict[str, str]:
    """child_env for a `shell` assertion: the run's config and HOME, with
    every auth variable dropped, inherited ANTHROPIC_API_KEY included."""
    return child_env(config, home, {}, parent)


def _suite_path(path: Path, config: Configuration | None) -> Path | None:
    if ".." in path.parts:
        return None
    prefixes = [Path("~/.claude"), Path("$HOME/.claude"), Path("$CLAUDE_CONFIG_DIR")]
    if config:
        prefixes.extend((config.config, config.home / ".claude", config.root))
    else:
        # Sanitized recordings replace temporary paths with $TMP.
        prefixes.extend((Path("$TMP"), Path(".")))
    for prefix in prefixes:
        if path.is_relative_to(prefix):
            return path.relative_to(prefix)
    return None


def _reads(call: ToolCall) -> Iterator[Path]:
    if call.name == "Read" and call.input.get("file_path"):
        yield Path(call.input["file_path"])
    elif call.name == "Bash":
        # Recognize a direct cat only. A path in quoted prose, a listing or
        # a command that might never execute is not evidence of a read.
        command = call.input.get("command", "")
        if any(c in command for c in ";&|<>`\n"):
            return
        try:
            words = shlex.split(command, comments=True)
        except ValueError:
            return
        if words and words[0] == "cat" and not {"--help", "--version"}.intersection(words):
            yield from (Path(word) for word in words[1:] if not word.startswith("-"))


def _actions(call: ToolCall, sequence: int, cwd: Path | None,
             config: Configuration | None) -> Iterator[Action]:
    def action(kind, subject):
        return Action(kind, subject, sequence, call.name, call.input, call.parent_tool_use_id)

    def relative(path: Path) -> str:
        if cwd and path.is_relative_to(cwd):
            return str(path.relative_to(cwd))
        return str(_suite_path(path, config) or path)

    if call.name == "Skill" and call.input.get("skill"):
        yield action("skill_load", call.input["skill"])
    elif call.name in AGENT_TOOLS:
        yield action("agent_start", call.input.get("subagent_type") or "general-purpose")
    elif call.name in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        path = call.input.get("file_path") or call.input.get("notebook_path")
        if path:
            yield action("file_edit", relative(Path(path)))
    elif call.name == "Bash":
        yield action("shell", call.input.get("command", ""))
    for path in _reads(call):
        yield action("file_read", relative(path))
        suite = _suite_path(path, config)
        if (suite and len(suite.parts) == 3 and suite.parts[0] == "skills"
                and suite.name == "SKILL.md"):
            if config and (config.config / suite).resolve() != config.root / suite:
                continue
            yield action("skill_load", suite.parent.name)


def classify(stop: str, is_error: bool, exit_status: int | None, timed_out: bool) -> str:
    """The error class of a run. `subtype` is never consulted: an API error
    still reports `subtype: success`, with `is_error: true`."""
    if timed_out:
        return "timeout"
    if stop in ("route", "window"):
        return "none"  # killed on purpose; the exit status is the signal's
    if stop != "result" or is_error or exit_status not in (0, None):
        return "error"
    return "none"


def read_stream(lines: Iterable[str], route_window: int | None) -> RunResult:
    """Parse stream-json lines from a live process or a recording.

    With a route window, reading stops at the `assistant` event carrying an
    Agent call (the subagent starts there) or once the main thread has made
    `route_window` calls and pending skill reads have returned. Skill loads
    and confirmed SKILL.md reads in the window are routes too, but reading
    goes on past them: a skill load has no side
    effects, and the expected skill may load after another one. With None it
    reads to the end, past any number of `result` events; the final text is
    the last one's.
    """
    parser = ClaudeParser(route_window)
    for line in lines:
        if parser.feed(line):
            break
    return parser.finish(exit_status=None, timed_out=False)


def _is_local_command_error(event: dict) -> bool:
    """A main-thread user message whose string content is the CLI's report of
    a slash command it could not expand. A tool result quoting the marker (a
    file being read, a subagent's output) is a list of blocks, not this."""
    content = event.get("message", {}).get("content")
    return (event.get("parent_tool_use_id") is None and isinstance(content, str)
            and LOCAL_COMMAND_ERROR in content)


# A routing run's route is what the main thread loads in its first 3 calls.
ROUTE_WINDOW = 3

CAPABILITIES = Capabilities(
    actions=frozenset({"agent_start", "skill_load", "file_read", "file_edit", "shell",
                       "final_response"}),
    complete_routing=True,
    native_tools=True,
    permissions=frozenset({"read-only", "workspace-write", "git-write"}),
)


class ClaudeParser:
    def __init__(self, route_window: int | None, config: Configuration | None = None):
        self.config = config
        self.capabilities = CAPABILITIES
        self.cwd: Path | None = None
        self.route_window = route_window
        self.calls: list[ToolCall] = []
        self.actions: list[Action] = []
        self.pending: dict[tuple[str | None, str | int], list[Action]] = {}
        self.plugins: tuple[str, ...] = ()
        self.model = ""
        self.last_text = ""
        self.result_text: str | None = None
        self.is_error = False
        self.main_calls = 0
        self.stop = "eof"

    def _awaiting_route(self) -> bool:
        return any(a.kind == "skill_load" and a.parent_tool_use_id is None
                   for reads in self.pending.values() for a in reads)

    def _results(self, event: dict) -> None:
        content = event.get("message", {}).get("content")
        if not isinstance(content, list):
            return
        for block in content:
            call_id = block.get("tool_use_id")
            if block.get("type") != "tool_result" or not isinstance(call_id, str) or not call_id:
                continue
            key = (event.get("parent_tool_use_id"), call_id)
            reads = self.pending.pop(key, [])
            if not block.get("is_error"):
                self.actions.extend(reads)

    def feed(self, line: str) -> bool:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            if line.strip():
                self.capabilities = replace(CAPABILITIES, complete_routing=False)
            return False
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            if event.get("cwd"):
                self.cwd = Path(event["cwd"])
            self.plugins = tuple(p.get("name", "") for p in event.get("plugins") or ())
            self.model = self.model or event.get("model") or ""
        elif kind == "result":
            # Background agents can prompt another turn after a first result.
            self.result_text = event.get("result") or ""
            self.is_error |= bool(event.get("is_error"))
            self.stop = "result"
        elif kind == "user":
            if _is_local_command_error(event):
                self.is_error = True
            self._results(event)
        elif kind == "assistant":
            if self.route_window is not None and self.main_calls >= self.route_window:
                return False
            parent = event.get("parent_tool_use_id")
            for block in event.get("message", {}).get("content", ()):
                if block.get("type") == "text" and parent is None:
                    self.last_text = block.get("text", "")
                if block.get("type") != "tool_use":
                    continue
                call = ToolCall(block.get("name", ""), block.get("input") or {}, parent)
                self.calls.append(call)
                reads = []
                for action in _actions(call, len(self.calls), self.cwd, self.config):
                    if call.name in ("Read", "Bash") and action.kind in ("file_read", "skill_load"):
                        reads.append(action)
                    else:
                        self.actions.append(action)
                if reads:
                    # A missing ID leaves a gap that no tool result can fill.
                    self.pending[parent, block.get("id") or len(self.calls)] = reads
                if parent is not None:
                    continue
                self.main_calls += 1
                if self.route_window is not None:
                    if call.name in AGENT_TOOLS:
                        self.stop = "route"
                        return True
                    if self.main_calls >= self.route_window:
                        break
        if (self.route_window is not None and self.main_calls >= self.route_window
                and not self._awaiting_route()):
            self.stop = "window"
            return True
        return False

    def finish(self, exit_status: int | None, timed_out: bool) -> RunResult:
        actions = tuple(sorted(self.actions, key=lambda action: action.sequence))
        routes = tuple(a.subject for a in actions if a.parent_tool_use_id is None
                       and a.kind in ("skill_load", "agent_start"))
        if self.pending:
            gaps = {}
            for reads in self.pending.values():
                for action in reads:
                    gaps.setdefault(action.kind, action.sequence)
            self.capabilities = replace(self.capabilities, gaps=gaps,
                                        actions=self.capabilities.actions.difference(gaps),
                                        complete_routing=self.capabilities.complete_routing
                                        and not self._awaiting_route())
        if self.result_text is not None:
            actions += (Action("final_response", self.result_text, len(self.calls) + 1, "result"),)
        return RunResult(
            tool_calls=tuple(self.calls), routes=routes,
            final_text=self.result_text if self.result_text is not None else self.last_text,
            stop=self.stop, exit_status=exit_status,
            error_class=classify(self.stop, self.is_error, exit_status, timed_out),
            plugins=self.plugins, model=self.model, actions=actions,
            capabilities=self.capabilities,
        )


# Exact fixture inspection commands. In particular, a branch name can turn
# git branch into a write and arbitrary sh arguments can execute anything.
REVIEW_SCRIPT = "~/.claude/skills/code-review-checklist/scripts/review-diff.sh"
INSPECTION_RULES = {
    "Bash(git diff)", "Bash(git diff HEAD)", "Bash(git diff --cached)",
    "Bash(git status*)", "Bash(git branch --show-current)",
    "Bash(git branch -a)", "Bash(git branch -a --no-merged HEAD)",
    "Bash(git rev-parse --verify main)", "Bash(git rev-list --count main..HEAD)",
    "Bash(git symbolic-ref --short refs/remotes/origin/HEAD)",
    "Bash(git log -1 --format='%H (%D)')", "Bash(git log --oneline)",
    "Bash(git log --oneline -10)", "Bash(git log --name-only --format=)",
    "Bash(git log --stat)",
    *(f"Bash(sh {REVIEW_SCRIPT}{args})" for args in ("", " --select", " main")),
}


def _permitted(tool: str, profile: str) -> bool:
    """An allowedTools rule preapproves a call even in dontAsk mode."""
    name = tool.partition("(")[0]
    if name in ("Read", "Grep", "Glob", "Skill", "Agent", "Task"):
        return True
    if name in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        return profile != "read-only"
    if tool in INSPECTION_RULES:
        return True
    if tool in ("Bash(git diff*)", "Bash(python3 -m unittest*)"):
        return profile != "read-only"
    return (profile == "git-write" and tool.startswith("Bash(")
            and tool.endswith(")") and tool[5:-1].strip() not in ("", "*"))


def _claude_sandbox() -> list[str]:
    executable = shutil.which("claude")
    if executable is None:
        raise ValueError("claude is not on PATH. Install Claude Code and re-run.")
    return [*sandbox(network=True), "--ro-bind", str(Path(executable).resolve()), "/claude"]


def _isolated_command(cmd: list[str], config: Configuration, case: Case) -> tuple[str, ...]:
    # Bind only the selected revision's inputs. The CLI can write state in
    # its private tmpfs home without ever changing the checkout or host config.
    args = _claude_sandbox()
    args += ["--dir", str(config.home), "--symlink", str(config.config), str(config.home / ".claude"),
             "--dir", str(config.config)]
    settings = str(config.config / "settings.json")
    args += ["--ro-bind", settings, settings]
    for skill in (config.config / "skills").glob("*"):
        args += ["--ro-bind", str(skill), str(skill)]
    for name in ("CLAUDE.md", "agents", "commands"):
        path = config.config / name
        if path.exists():
            if path.resolve() != config.root / "platforms/claude" / name:
                raise ValueError(f"Expected Claude configuration in this revision at {path}")
            args += ["--ro-bind", str(path), str(path)]
    # live_process starts bwrap in the fixture. A nested read-only mount
    # also prevents renaming .git out of the way in workspace-write mode.
    mount = "--ro-bind" if case.permissions == "read-only" else "--bind"
    args += [mount, ".", "/fixture"]
    if case.permissions == "workspace-write":
        args += ["--ro-bind", ".git", "/fixture/.git"]
    return (*args, "--chdir", "/fixture", "--", "/claude", *cmd[1:])


class ClaudeHarness:
    name = "claude"
    capabilities = CAPABILITIES

    version = ""

    def preflight(self, options: Options) -> None:
        args = _claude_sandbox()
        if not _auth(options.auth):
            raise ValueError(
                "no auth for claude. Run `claude setup-token`, then set "
                "CLAUDE_CODE_OAUTH_TOKEN or ANTHROPIC_API_KEY in the environment or env file."
            )
        if options.effort is not None:
            raise ValueError("Claude evals do not support an effort override")

        check_sandbox()
        self.version = subprocess.check_output(
            [*args, "--dir", "/home/eval", "--chdir", "/home/eval", "--", "/claude", "--version"],
            env={"HOME": "/home/eval", "PATH": os.defpath}, text=True, timeout=10,
            stderr=subprocess.DEVNULL).strip()

    @contextmanager
    def prepare(self, root: Path) -> Iterator[Configuration]:
        config = build_config(root)
        try:
            with tempfile.TemporaryDirectory(prefix="evals-home-") as tmp:
                home = Path(tmp)
                (home / ".claude").symlink_to(config)
                yield Configuration(root.resolve(), config, home)
        finally:
            shutil.rmtree(config, ignore_errors=True)

    def check_permissions(self, case: Case) -> tuple[str, ...] | None:
        grants = None if isinstance(case, RoutingCase) else case.allowed_tools
        if case.permissions not in self.capabilities.permissions:
            raise UnsupportedAssertion(f"Unknown Claude permissions: {case.permissions}")
        for tool in grants or ():
            if not _permitted(tool, case.permissions):
                raise UnsupportedAssertion(f"Claude cannot grant {tool} under {case.permissions}")
        return grants

    def command(self, case: Case, config: Configuration, options: Options) -> Invocation:
        grants = self.check_permissions(case)
        allowed = grants or ()
        # Skills may cite the isolated config path or the installed home alias.
        allowed += tuple(tool.replace("~/.claude", str(config.config))
                         for tool in allowed if REVIEW_SCRIPT in tool)
        denied = ["PowerShell"]
        if case.permissions == "read-only" or grants == ():
            denied.extend(("Edit", "Write", "MultiEdit", "NotebookEdit"))
            if not any(tool.startswith("Bash(") for tool in allowed):
                denied.append("Bash")
        elif case.permissions == "workspace-write":
            denied.extend(("Edit(./.git/**)", "Write(./.git/**)", "NotebookEdit(./.git/**)"))
        if grants is None and case.permissions != "read-only":
            allowed = ("Edit", "Write")
            if case.permissions == "git-write":
                allowed += ("Bash(git *)",)
        cmd = claude_command(case.prompt, allowed_tools=allowed, model=options.model,
                             permission_mode="dontAsk", denied_tools=denied)
        env = child_env(config.config, config.home, options.auth, {"PATH": os.defpath})
        return Invocation(_isolated_command(cmd, config, case), env)

    def parser(self, case: Case, *, config: Configuration | None = None,
               fixture: Path | None = None) -> ClaudeParser:
        return ClaudeParser(ROUTE_WINDOW if isinstance(case, RoutingCase) else None, config)
