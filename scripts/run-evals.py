#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml"]
# ///
"""Run the routing and behavior evals against a base ref and the working tree.

Each side gets its own Claude Code config directory built from that side's
suite, so the same prompts run once against `--base` (a detached worktree) and
once against this working tree, uncommitted edits included.

    scripts/run-evals.py                          every case against main, 3 runs each
    scripts/run-evals.py --base REF               compare against another ref
    scripts/run-evals.py --only 'behavior/*'      only the cases whose id matches
    scripts/run-evals.py --runs 5 --out r.md      more runs; report to a file
    scripts/run-evals.py --findings f.json        also the runs of cases needing triage, as JSON

Cases always come from this working tree's evals/; the base ref supplies only
the suite under test. Case ids, for --only (an fnmatch glob):

    behavior/<dir>        one per evals/behavior/<dir>/case.yaml
    routing/<target>      one per evals/routing.yaml entry, named for its
                          `expect`, or the first `any_of` member; a name used
                          by more than one entry gets -1, -2, ... in file
                          order on every use (routing/none-1 .. none-6)

A routing entry runs in an empty directory, or, when it names a `fixture`
under evals/, in a repo built from it the way a behavior fixture is.

A case the main pass scores REGRESSION or FIXED is confirmed: 10 more runs per
side, then rescored on all of them. It keeps that status only when the gap is
too wide for noise (Fisher's exact test); otherwise it is UNSTABLE, or PASS or
FAIL when the sides now agree. The report (markdown, stdout unless --out) shows
the combined rates and ends with the marker that scripts/check-eval-report.py
looks for. Exit status: 2 on a setup problem, 1
when any case is a REGRESSION after confirmation, 0 otherwise.

Auth comes from CLAUDE_CODE_OAUTH_TOKEN or ANTHROPIC_API_KEY in the
environment, or else from `.env` at the suite root (see `.env.example`;
--env-file names another file). The value is placed only in the environment
of the `claude` subprocesses; it is never printed or written anywhere else.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from collections.abc import Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from dataclasses import dataclass, replace
from itertools import islice
from math import comb, isfinite
from pathlib import Path
from typing import get_args

import yaml

from eval_harness import (
    Action, ActionKind, BehaviorCase, Capabilities, Case, Permission, RoutingCase,
    UnsupportedAssertion, Verdict,
)

import prose_score  # scripts/, beside this file, which Python puts on sys.path

from eval_claude import (
    AGENT_TOOLS, ROUTE_WINDOW, ClaudeHarness, ClaudeParser, assertion_env, build_config, child_env,
    classify, claude_command, load_env, read_stream, resolve_auth,
)
from eval_harness import Options, RunResult, ToolCall

# Grace period between SIGTERM and SIGKILL for a claude process group.
KILL_GRACE_SECONDS = 5


class SetupError(Exception):
    """A preflight check failed; the message says how to fix it."""


# --- Preflight --------------------------------------------------------------


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


@dataclass(frozen=True)
class Setup:
    auth: dict[str, str]
    base_sha: str


def preflight(
    head: Path, base_ref: str, environ: Mapping[str, str], env_file: Path | None = None
) -> Setup:
    """Check the prerequisites for a run, or raise SetupError with the fix.

    `env_file` defaults to `<head>/.env`. Also prunes worktree records left by
    a run that was killed before cleanup.
    """
    auth = resolve_auth(environ, env_file or head / ".env") or {}
    try:
        ClaudeHarness().preflight(Options(auth=auth))
    except ValueError as err:
        raise SetupError(str(err)) from err
    try:
        base_sha = git(head, "rev-parse", "--verify", "--end-of-options", f"{base_ref}^{{commit}}")
    except subprocess.CalledProcessError:
        raise SetupError(
            f"--base {base_ref} does not resolve to a commit. Fetch it "
            f"(`git fetch origin {base_ref}`) or pass an existing ref."
        ) from None
    git(head, "worktree", "prune")
    return Setup(auth=auth, base_sha=base_sha)


# --- Config directories and the base worktree -------------------------------


def remove_tree(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)


@contextmanager
def base_worktree(head: Path, sha: str) -> Iterator[Path]:
    """Check `sha` out as a detached worktree; remove it on exit."""
    parent = Path(tempfile.mkdtemp(prefix="evals-base-"))
    tree = parent / "suite"
    try:
        git(head, "worktree", "add", "--detach", "--quiet", str(tree), sha)
        yield tree
    finally:
        subprocess.run(
            ["git", "-C", str(head), "worktree", "remove", "--force", str(tree)],
            capture_output=True,
        )
        remove_tree(parent)
        subprocess.run(["git", "-C", str(head), "worktree", "prune"], capture_output=True)


@dataclass(frozen=True)
class Side:
    """One side of the comparison: its config dir and the HOME its runs use.

    home/.claude links to config, because a skill or an older base's command
    may name `~/.claude/...` literally and would otherwise run the live suite's
    files.
    """

    name: str
    config: Path
    home: Path


@contextmanager
def side_dirs(name: str, root: Path) -> Iterator[Side]:
    with ClaudeHarness().prepare(root) as config:
        yield Side(name=name, config=config.config, home=config.home)


@dataclass(frozen=True)
class Sides:
    base: Side
    head: Side


@contextmanager
def eval_sides(head: Path, base_sha: str) -> Iterator[Sides]:
    """Yield both sides; remove their directories and the base worktree on exit."""
    with base_worktree(head, base_sha) as base_root:
        with side_dirs("base", base_root) as base, side_dirs("head", head) as head_side:
            yield Sides(base=base, head=head_side)


# --- Running claude ---------------------------------------------------------


# Live claude process groups, so a stop signal can reach them: each run starts
# a new session, which keeps the terminal's Ctrl-C from arriving on its own.
_live: set[subprocess.Popen] = set()
_live_lock = threading.Lock()
# Set by the stop-signal handler; no run starts after it.
_stopping = threading.Event()


class Interrupted(Exception):
    """A run was not started because the runner is shutting down."""


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(KILL_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def kill_live_runs() -> None:
    with _live_lock:
        procs = list(_live)
    for proc in procs:
        _kill_group(proc)


def run_claude(
    cmd: Sequence[str],
    env: Mapping[str, str],
    scratch: Path,
    timeout: float,
    route_window: int | None,
) -> RunResult:
    """Run claude in `scratch` and parse its stream until it is done.

    The process is killed at an Agent call or when the route window closes
    (see read_stream), or after `timeout` seconds. stdin is /dev/null, so the
    CLI does not wait for piped input, and stderr is discarded. Raises
    Interrupted instead of starting once a stop signal has arrived.
    """
    # Started under the lock, so a stop signal either sees this process in _live
    # or is seen here before it starts.
    with _live_lock:
        if _stopping.is_set():
            raise Interrupted
        proc = subprocess.Popen(
            list(cmd), cwd=scratch, env=dict(env), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
            start_new_session=True,
        )
        _live.add(proc)
    timed_out = threading.Event()

    def expire() -> None:
        timed_out.set()
        _kill_group(proc)

    timer = threading.Timer(timeout, expire)
    timer.daemon = True
    timer.start()
    try:
        stream = ClaudeParser(route_window)
        for line in proc.stdout:
            if stream.feed(line):
                break
    finally:
        timer.cancel()
        if proc.poll() is None:
            _kill_group(proc)
        exit_status = proc.wait()
        proc.stdout.close()
        with _live_lock:
            _live.discard(proc)
    return stream.finish(exit_status, timed_out.is_set())


# --- Cases ------------------------------------------------------------------

# Seconds. A negative case answers without tools, so it runs to the result.
ROUTING_TIMEOUT = 180
DEFAULT_BEHAVIOR_TIMEOUT = 300
SHELL_ASSERT_TIMEOUT = 60
HARNESSES = ("claude", "codex")
COMMON_KEYS = {"prompt", "fixture", "harnesses", "permissions", "overrides"}
CASE_KEYS = COMMON_KEYS | {"allowed_tools", "timeout", "stage", "assert"}
ROUTING_KEYS = COMMON_KEYS | {"expect", "any_of"}


def _native_prompt(prompt: str, harness: str, root: Path) -> str:
    """Translate standalone workflow tokens using the case suite's frontmatter."""
    source, target = ("/", "$") if harness == "codex" else ("$", "/")

    def translate(match: re.Match) -> str:
        name = match[1]
        path = root / "skills" / name / "SKILL.md"
        if path.is_file():
            parts = path.read_text().split("---", 2)
            if len(parts) == 3 and not parts[0].strip():
                metadata = yaml.safe_load(parts[1])
                if isinstance(metadata, dict) and metadata.get("disable-model-invocation") is True:
                    return target + name
        return match[0]

    token = re.escape(source) + r"([a-z][a-z0-9-]*)(?=$|\s|[.,!?;:)](?=\s|$))"
    return re.sub(r"(?<!\S)" + token, translate, prompt)


def _effective(data: dict, harness: str, where: str, root: Path, *, behavior: bool) -> dict | None:
    """Validate all applicable variants even when requesting just one."""
    names = data.get("harnesses", list(HARNESSES))
    if harness not in HARNESSES or not isinstance(names, list) or not names or not all(
            name in HARNESSES for name in names) or len(set(names)) != len(names):
        raise SetupError(f"{where}: invalid harnesses {names!r} for {harness}")
    overrides = data.get("overrides", {})
    if not isinstance(overrides, dict) or set(overrides) - set(names):
        raise SetupError(f"{where}: overrides must name applicable harnesses")
    profiles = get_args(Permission)
    profile = data.get("permissions", "read-only")
    if profile not in profiles:
        raise SetupError(f"{where}: invalid permissions {profile!r}")
    base_tools = data.get("allowed_tools", [])
    if not isinstance(base_tools, list) or not all(isinstance(t, str) and t for t in base_tools):
        raise SetupError(f"{where}: allowed_tools is a list of tool rules")
    selected = None
    for name in names:
        override = overrides.get(name, {})
        keys = {"prompt", "permissions"}
        if behavior:
            keys.add("assert")
            if name == "claude":
                keys.add("allowed_tools")
        if not isinstance(override, dict) or set(override) - keys:
            raise SetupError(f"{where}: invalid {name} override, expected keys {sorted(keys)}")
        permissions = override.get("permissions", profile)
        if permissions not in profiles or profiles.index(permissions) > profiles.index(profile):
            raise SetupError(f"{where}: invalid or expanded {name} permissions")
        prompt = override.get("prompt", data["prompt"])
        if not isinstance(prompt, str) or not prompt.strip():
            raise SetupError(f"{where}: needs a {name} prompt")
        effective = dict(prompt=prompt, permissions=permissions)
        if behavior:
            shared, extra = data.get("assert", []), override.get("assert", [])
            if not isinstance(shared, list) or not isinstance(extra, list) or not (shared or extra):
                raise SetupError(f"{where}: assert needs at least one assertion for {name}")
            for assertion in shared + extra:
                if problem := assertion_problem(assertion):
                    raise SetupError(f"{where}: {problem} ({name})")
            tools = override.get("allowed_tools", base_tools)
            if not isinstance(tools, list) or not all(isinstance(t, str) and t for t in tools):
                raise SetupError(f"{where}: allowed_tools is a list of tool rules")
            if "allowed_tools" in data and set(tools) - set(base_tools):
                raise SetupError(f"{where}: {name} override expands allowed_tools")
            effective.update(asserts=tuple(shared + extra),
                             allowed_tools=tuple(tools) if name == "claude" else ())
        if name == harness:
            if "prompt" not in override:
                effective["prompt"] = _native_prompt(prompt, harness, root)
            selected = effective
    return selected


def _load_yaml(path: Path, where: str) -> object:
    try:
        return yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError) as err:
        raise SetupError(f"{where}: cannot load {path}: {err}") from None


def routing_ids(keys: Sequence[str]) -> list[str]:
    """`routing/<key>` per entry; a key used more than once is numbered on
    every use, in file order (`routing/none-1`, `routing/none-2`)."""
    total = {key: keys.count(key) for key in keys}
    seen: dict[str, int] = {}
    ids = []
    for key in keys:
        if total[key] == 1:
            ids.append(f"routing/{key}")
        else:
            seen[key] = seen.get(key, 0) + 1
            ids.append(f"routing/{key}-{seen[key]}")
    return ids


def named_fixture(evals: Path, value: object, where: str) -> Path:
    """The fixture directory a routing entry's or behavior case's `fixture`
    key names: a path relative to evals/, inside it, holding before/."""
    if not isinstance(value, str) or not value:
        raise SetupError(f"{where}: fixture is a path under evals/")
    if Path(value).is_absolute():
        raise SetupError(f"{where}: fixture {value!r} must be relative to and under evals/")
    fixture = evals
    for part in Path(value).parts:
        fixture = fixture / part
        if fixture.is_symlink():
            raise SetupError(f"{where}: fixture {value!r} uses a symlink")
    fixture = fixture.resolve()
    if not fixture.is_relative_to(evals.resolve()):
        raise SetupError(f"{where}: fixture {value!r} is not under evals/")
    if not (fixture / "before").is_dir():
        raise SetupError(f"{where}: fixture {value!r} needs a before/ directory under evals/")
    reject_symlinks(fixture, where)
    return fixture


def reject_symlinks(fixture: Path, where: str) -> None:
    """Fixtures are copied into scratch with links followed, so a link could
    pull anything on this machine, a .env included, where the model can read it."""
    for part in ("before", "branch", "main", "after"):
        top = fixture / part
        if top.is_symlink():
            raise SetupError(f"{where}: fixture {part}/ is a symlink")
        for dirpath, dirnames, filenames in os.walk(top):
            for name in dirnames + filenames:
                if (Path(dirpath) / name).is_symlink():
                    rel = (Path(dirpath) / name).relative_to(fixture)
                    raise SetupError(f"{where}: fixture holds a symlink, {rel}")


def load_routing(path: Path, harness: str = "claude") -> list[RoutingCase]:
    """Load applicable routing cases. Number duplicate targets before filtering."""
    if harness not in HARNESSES:
        raise SetupError(f"unknown harness {harness!r}")
    entries = _load_yaml(path, "evals/routing.yaml")
    if not isinstance(entries, list):
        raise SetupError("evals/routing.yaml: expected a list of entries")
    parsed = []
    fixtures = []
    variants = []
    for n, entry in enumerate(entries, 1):
        where = f"evals/routing.yaml entry {n}"
        if not isinstance(entry, dict) or not isinstance(entry.get("prompt"), str):
            raise SetupError(f"{where}: needs a prompt")
        if unknown := sorted(set(entry) - ROUTING_KEYS, key=str):
            raise SetupError(f"{where}: unknown keys {unknown}")
        if ("expect" in entry) == ("any_of" in entry):
            raise SetupError(f"{where}: needs exactly one of expect or any_of")
        if "expect" in entry:
            expect = entry["expect"]
            if not isinstance(expect, str) or not expect:
                raise SetupError(f"{where}: expect names a skill, an agent, or none")
            parsed.append((expect, frozenset() if expect == "none" else frozenset({expect})))
        else:
            members = entry["any_of"]
            if not isinstance(members, list) or not members or not all(
                isinstance(m, str) and m for m in members
            ):
                raise SetupError(f"{where}: any_of is a non-empty list of names")
            parsed.append((members[0], frozenset(members)))
        variants.append(_effective(entry, harness, where, path.parent.parent, behavior=False))
        fixtures.append(named_fixture(path.parent, entry["fixture"], where)
                        if "fixture" in entry else None)
    ids = routing_ids([key for key, _ in parsed])
    return [
        RoutingCase(id=case_id, targets=targets, fixture=fixture, **variant)
        for case_id, variant, (_, targets), fixture in zip(ids, variants, parsed, fixtures)
        if variant is not None
    ]


def load_behavior(case_dir: Path, harness: str = "claude") -> BehaviorCase | None:
    """Return the effective behavior case, or None for an excluded harness."""
    case_id = f"behavior/{case_dir.name}"
    data = _load_yaml(case_dir / "case.yaml", case_id)
    if not isinstance(data, dict) or not isinstance(data.get("prompt"), str):
        raise SetupError(f"{case_id}: case.yaml needs a prompt")
    if unknown := sorted(set(data) - CASE_KEYS, key=str):
        raise SetupError(f"{case_id}: unknown case.yaml keys {unknown}")
    variant = _effective(data, harness, case_id, case_dir.parents[2], behavior=True)
    timeout = data.get("timeout", DEFAULT_BEHAVIOR_TIMEOUT)
    if type(timeout) not in (int, float) or not isfinite(timeout) or timeout <= 0:
        raise SetupError(f"{case_id}: timeout must be a positive number")
    if not isinstance(data.get("stage", False), bool):
        raise SetupError(f"{case_id}: stage must be a boolean")
    fixture = case_dir / "fixture"
    if fixture.is_symlink():
        raise SetupError(f"{case_id}: fixture/ is a symlink")
    if "fixture" in data:
        if fixture.exists():
            raise SetupError(f"{case_id}: takes a fixture: key or a fixture/ directory, not both")
        fixture = named_fixture(case_dir.parent.parent, data["fixture"], case_id)
    elif fixture.exists() and not (fixture / "before").is_dir():
        raise SetupError(f"{case_id}: fixture/ needs a before/ directory")
    elif fixture.is_dir():
        reject_symlinks(fixture, case_id)
    if variant is None:
        return None
    return BehaviorCase(
        id=case_id,
        **variant,
        timeout=float(timeout),
        stage=data.get("stage", False),
        fixture=fixture if fixture.is_dir() else None,
    )


def load_cases(root: Path, harness: str = "claude") -> list[Case]:
    """Load effective cases for one harness, omitting exclusions after numbering.
    Call once per harness and join by id for coverage. Shared assertions precede
    override assertions. Only Claude receives allowed_tools. Overrides may narrow
    permissions and tool lists. An explicit prompt override is used verbatim."""
    evals = root / "evals"
    cases: list[Case] = list(load_routing(evals / "routing.yaml", harness))
    behavior = evals / "behavior"
    if behavior.is_dir():
        for directory in sorted(behavior.iterdir()):
            if (directory / "case.yaml").is_file():
                case = load_behavior(directory, harness)
                if case is not None:
                    cases.append(case)
    return cases


def select(cases: Sequence[Case], pattern: str | None) -> list[Case]:
    """The cases whose id matches the --only glob; all of them for None."""
    if pattern is None:
        return list(cases)
    chosen = [c for c in cases if fnmatch.fnmatchcase(c.id, pattern)]
    if not chosen:
        raise SetupError(
            f"--only {pattern!r} matches no case. Ids look like routing/why, "
            "routing/none-1, or behavior/commit-conventions."
        )
    return chosen


# --- Fixtures ---------------------------------------------------------------

FIXTURE_IDENTITY = (("user.name", "evals"), ("user.email", "evals@localhost"))


def _fixture_git_env() -> dict[str, str]:
    """No GIT_* variables from a calling hook, and no global or system
    config, so signing, hooks, or templates on this machine stay out."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    return env


def prepare_fixture(fixture: Path | None, scratch: Path, stage: bool) -> None:
    """Make `scratch` a git repo holding the case's fixture.

    The repo gets the fixed identity in its local config; before/ becomes
    exactly one commit on main. A branch/ directory becomes one commit on a
    `feature` branch cut from it, and a main/ directory one commit on main
    after the cut, so main has moved on; the repo is left on `feature` when
    branch/ exists. after/ is then copied over as uncommitted changes,
    staged when `stage` is set. With no fixture the repo is left empty, with
    the identity and no commit.
    """
    env = _fixture_git_env()

    def run_git(*args: str) -> None:
        subprocess.run(["git", "-C", str(scratch), *args], env=env, check=True,
                       capture_output=True)

    run_git("init", "-q", "-b", "main")
    for key, value in FIXTURE_IDENTITY:
        run_git("config", key, value)
    if fixture is None:
        return
    shutil.copytree(fixture / "before", scratch, dirs_exist_ok=True)
    run_git("add", "-A")
    run_git("commit", "-q", "-m", "Initial commit")
    branch, later = fixture / "branch", fixture / "main"
    if branch.is_dir():
        commit_overlay(run_git, branch, scratch, ("-b", "feature"), "Branch commit")
    if later.is_dir():
        commit_overlay(run_git, later, scratch, ("main",), "Main moves on")
    if branch.is_dir() and later.is_dir():
        run_git("checkout", "-q", "feature")
    after = fixture / "after"
    if after.is_dir():
        # shutil.copy, not the default copy2: a kept mtime can match the
        # committed file's, and git then misses a same-size edit.
        shutil.copytree(after, scratch, dirs_exist_ok=True, copy_function=shutil.copy)
        if stage:
            run_git("add", "-A")


def commit_overlay(run_git, overlay: Path, scratch: Path,
                   checkout: tuple[str, ...], message: str) -> None:
    """Run `git checkout -q <checkout>`, copy `overlay` over the tree, and
    commit it as `message`."""
    run_git("checkout", "-q", *checkout)
    shutil.copytree(overlay, scratch, dirs_exist_ok=True, copy_function=shutil.copy)
    run_git("add", "-A")
    run_git("commit", "-q", "-m", message)


# --- Assertions -------------------------------------------------------------
#
# Each assertion is a one-key mapping, {type: spec}. Every regex is applied
# with re.search and no default flags; a case writes (?i) or (?m) inline.


def _patterns_problem(spec: dict, keys: Sequence[str]) -> str | None:
    for key in keys:
        patterns = spec.get(key, [])
        if not isinstance(patterns, list) or not all(isinstance(p, str) for p in patterns):
            return f"{key} is a list of regexes"
        for pattern in patterns:
            try:
                re.compile(pattern)
            except re.error as err:
                return f"bad regex {pattern!r}: {err}"
    return None


ACTION_KINDS = get_args(ActionKind)


def _first_action(result: RunResult, matcher: str) -> Action | None:
    kind, _, pattern = matcher.partition(":")
    _capabilities(result).require(kind)
    return next((action for action in result.actions
                 if action.kind == kind and re.search(pattern, action.subject)), None)


def _capabilities(result: RunResult) -> Capabilities:
    # Legacy Claude streams predate normalized evidence.
    return getattr(result, "capabilities", Capabilities(
        actions=frozenset({"final_response"}), native_tools=True, complete_routing=True))


def _matcher_problem(matcher: object, *, native: bool = False) -> str | None:
    if not isinstance(matcher, str):
        return "expected an action[:regex] matcher"
    kind, separator, pattern = matcher.partition(":")
    if native:
        if not re.fullmatch(r"(?:[A-Z]|mcp__)[\w-]*", kind):
            return f"invalid native tool matcher {matcher!r}"
    elif kind not in ACTION_KINDS:
        return f"unknown action {kind!r}"
    if separator and not pattern:
        return f"empty regex in {matcher!r}"
    return _patterns_problem({"matcher": [pattern]}, ["matcher"])


def _negative_matchers_problem(spec: object) -> str | None:
    if not isinstance(spec, list) or not spec:
        return "action_not_called needs a non-empty list of matchers"
    return next((problem for item in spec if (problem := _matcher_problem(item))), None)


def _order_problem(spec: object) -> str | None:
    if not isinstance(spec, dict) or set(spec) != {"first", "before"}:
        return "order needs first and before matchers"
    first = spec["first"]
    native = isinstance(first, str) and first.partition(":")[0] not in ACTION_KINDS
    return _matcher_problem(first, native=native) or _matcher_problem(spec["before"], native=native)


def _names_problem(kind: str) -> object:
    def problem(spec: object) -> str | None:
        if not isinstance(spec, list) or not spec or not all(isinstance(s, str) for s in spec):
            return f"{kind} is a non-empty list of names"
        return None
    return problem


def _final_text_problem(spec: object) -> str | None:
    if not isinstance(spec, dict) or set(spec) - {"match", "not_match"} or not spec:
        return "final_text takes match and/or not_match"
    return _patterns_problem(spec, ["match", "not_match"])


def _shell_problem(spec: object) -> str | None:
    if not isinstance(spec, dict) or not isinstance(spec.get("run"), str) \
            or set(spec) - {"run", "match", "not_match"} \
            or not ({"match", "not_match"} & set(spec)):
        return "shell takes run and match and/or not_match"
    return _patterns_problem(spec, ["match", "not_match"])


def _prose_problem(spec: object) -> str | None:
    source = spec.get("source") if isinstance(spec, dict) else None
    shell_source = isinstance(source, dict) and set(source) == {"shell"} \
        and isinstance(source["shell"], str)
    if not isinstance(spec, dict) or set(spec) - {"source", "limits"} \
            or not (source == "final_text" or shell_source):
        return "prose takes source: final_text or source: {shell: <command>}, and optional limits"
    limits = spec.get("limits", {})
    if not isinstance(limits, dict) or not all(
            isinstance(v, (int, float)) and not isinstance(v, bool) for v in limits.values()):
        return "prose limits map a metric name to a number"
    try:
        prose_score.failed(prose_score.score(""), limits)
    except ValueError as err:
        return str(err)
    return None


ASSERTION_SHAPES = {
    "action_called": _matcher_problem,
    "action_not_called": _negative_matchers_problem,
    "order": _order_problem,
    "tool_not_called": _names_problem("tool_not_called"),
    "final_text": _final_text_problem,
    "shell": _shell_problem,
    "no_paths": _names_problem("no_paths"),
    "prose": _prose_problem,
}


def assertion_problem(assertion: object) -> str | None:
    """Why `assertion` is malformed, or None when it is well formed."""
    if not isinstance(assertion, dict) or len(assertion) != 1:
        return f"an assertion is a one-key mapping, not {assertion!r}"
    [(kind, spec)] = assertion.items()
    if kind not in ASSERTION_SHAPES:
        return f"unknown assertion type {kind!r} (known: {', '.join(ASSERTION_SHAPES)})"
    return ASSERTION_SHAPES[kind](spec)


def _is_tool(call: ToolCall, tool: str) -> bool:
    return call.name == tool or (call.name in AGENT_TOOLS and tool in AGENT_TOOLS)


def _call_subject(call: ToolCall) -> str:
    """What a `<tool>:<regex>` regex runs against: a Bash call's command,
    otherwise the call's whole input as JSON."""
    if call.name == "Bash":
        return str(call.input.get("command", ""))
    return json.dumps(call.input, sort_keys=True)


def _first_index(calls: Sequence[ToolCall], tool: str, pattern: str = "") -> int | None:
    for index, c in enumerate(calls):
        if _is_tool(c, tool) and (not pattern or re.search(pattern, _call_subject(c))):
            return index
    return None


def _regex_failure(text: str, spec: dict, what: str) -> str | None:
    for pattern in spec.get("match", ()):
        if not re.search(pattern, text):
            return f"{what} does not match {pattern!r}"
    for pattern in spec.get("not_match", ()):
        if re.search(pattern, text):
            return f"{what} matches {pattern!r}"
    return None


def _check_action_called(spec: str, result: RunResult, scratch: Path,
                         env: Mapping[str, str]) -> str | None:
    return None if _first_action(result, spec) else f"action_called: no {spec} action"


def _check_action_not_called(spec: list, result: RunResult, scratch: Path,
                             env: Mapping[str, str]) -> str | None:
    called = [matcher for matcher in spec if _first_action(result, matcher)]
    return f"action_not_called: {', '.join(called)} called" if called else None


def _check_order(spec: dict, result: RunResult, scratch: Path, env: Mapping[str, str]) -> str | None:
    tool, _, pattern = spec["first"].partition(":")
    if tool in ACTION_KINDS:
        first_action = _first_action(result, spec["first"])
        before_action = _first_action(result, spec["before"])
        if first_action is None:
            return f"order: no {spec['first']} action"
        if before_action is not None and not first_action.precedes(before_action):
            return f"order: {spec['before']} came before {spec['first']}"
        return None
    first = _first_index(result.tool_calls, tool, pattern)
    if first is None:
        return f"order: no {spec['first']} call"
    before_tool, _, before_pattern = spec["before"].partition(":")
    before = _first_index(result.tool_calls, before_tool, before_pattern)
    if before is not None and before < first:
        return f"order: {spec['before']} (call {before + 1}) came before {spec['first']} (call {first + 1})"
    return None


def _check_tool_not_called(spec: list, result: RunResult, scratch: Path,
                           env: Mapping[str, str]) -> str | None:
    called = sorted({c.name for c in result.tool_calls for tool in spec if _is_tool(c, tool)})
    return f"tool_not_called: {', '.join(called)} called" if called else None


def _check_final_text(spec: dict, result: RunResult, scratch: Path,
                      env: Mapping[str, str]) -> str | None:
    failure = _regex_failure(result.final_text, spec, "final_text")
    return failure and f"{failure}; text: {result.final_text[:300]!r}"


def _run_shell(command: str, scratch: Path, env: Mapping[str, str]) -> tuple[str, str | None]:
    """The command's stdout, and why it failed or None: a timeout or a nonzero exit."""
    try:
        proc = subprocess.run(command, shell=True, cwd=scratch, env=dict(env),
                              stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=SHELL_ASSERT_TIMEOUT)
    except subprocess.TimeoutExpired:
        return "", f"shell `{command}` timed out"
    if proc.returncode != 0:
        return proc.stdout, f"shell `{command}` exited {proc.returncode}: {proc.stderr.strip()[:200]!r}"
    return proc.stdout, None


def _check_shell(spec: dict, result: RunResult, scratch: Path, env: Mapping[str, str]) -> str | None:
    stdout, failure = _run_shell(spec["run"], scratch, env)
    return failure or _regex_failure(stdout, spec, f"shell `{spec['run']}`")


def _check_no_paths(spec: list, result: RunResult, scratch: Path, env: Mapping[str, str]) -> str | None:
    found = sorted({str(p.relative_to(scratch)) for pattern in spec for p in scratch.glob(pattern)})
    return f"no_paths: found {', '.join(found)}" if found else None


def _check_prose(spec: dict, result: RunResult, scratch: Path, env: Mapping[str, str]) -> str | None:
    source = spec["source"]
    if source == "final_text":
        text = result.final_text
    else:
        text, failure = _run_shell(source["shell"], scratch, env)
        if failure:
            return f"prose: {failure}"
    limits = spec.get("limits")
    scored = prose_score.score(text)
    over = [prose_score.explain(scored, name, limits)
            for name in prose_score.failed(scored, limits)]
    return f"prose: {' | '.join(over)}" if over else None


CHECKS = {
    "action_called": _check_action_called,
    "action_not_called": _check_action_not_called,
    "order": _check_order,
    "tool_not_called": _check_tool_not_called,
    "final_text": _check_final_text,
    "shell": _check_shell,
    "no_paths": _check_no_paths,
    "prose": _check_prose,
}


def check_assertion(assertion: dict, result: RunResult, scratch: Path,
                    env: Mapping[str, str]) -> str | None:
    """Why the run fails a well-formed assertion, or None when it holds.

    Tool calls are judged in stream order, subagent and fork calls included.
    `shell` and a `prose` shell source run in `scratch` with `env`; `no_paths`
    globs relative to it. Missing evidence raises UnsupportedAssertion for judge().
    """
    [(kind, spec)] = assertion.items()
    if kind == "final_text" or (kind == "prose" and spec["source"] == "final_text"):
        _capabilities(result).require("final_response")
    native_order = kind == "order" and spec["first"].partition(":")[0] not in ACTION_KINDS
    if kind == "tool_not_called" or native_order:
        if not _capabilities(result).native_tools:
            raise UnsupportedAssertion(f"{kind} requires native tool evidence")
    return CHECKS[kind](spec, result, scratch, env)


# --- Scoring ----------------------------------------------------------------


def judge(case: Case, result: RunResult, scratch: Path, env: Mapping[str, str]) -> Verdict:
    """A routing run passes when its route holds a target (other loads
    alongside it notwithstanding), or is empty for `expect: none`; a behavior
    run passes when every assertion holds."""
    if result.error_class == "error":
        return Verdict(False, False, f"error: {result.final_text[:120]!r}")
    if result.error_class == "timeout":
        return Verdict(False, True, "timeout")
    try:
        if isinstance(case, RoutingCase):
            if not case.targets:
                _capabilities(result).require_negative_routing()
            routes = set(result.routes)
            passed = bool(case.targets & routes) if case.targets else not routes
            return Verdict(passed, True, "route: " + (", ".join(result.routes) or "none"))
        failures = [f for a in case.asserts if (f := check_assertion(a, result, scratch, env))]
    except UnsupportedAssertion as err:
        return err.verdict()
    return Verdict(not failures, True, "; ".join(failures) or "every assertion holds")


@dataclass(frozen=True)
class Rate:
    passes: int
    counted: int
    errors: int

    @classmethod
    def of(cls, verdicts: Iterable[Verdict]) -> Rate:
        verdicts = list(verdicts)
        counted = [v for v in verdicts if v.counted]
        return cls(passes=sum(v.passed for v in counted), counted=len(counted),
                   errors=len(verdicts) - len(counted))

    @property
    def passing(self) -> bool:
        return 3 * self.passes >= 2 * self.counted

    def __str__(self) -> str:
        text = f"{self.passes}/{self.counted}"
        return f"{text}, {self.errors} err" if self.errors else text


def status(base: Rate, head: Rate) -> str:
    """A side passes at >= 2/3 of its counted runs; fewer than 2 counted
    runs on either side is INCONCLUSIVE, so errors never pose as regressions."""
    if base.counted < 2 or head.counted < 2:
        return "INCONCLUSIVE"
    if base.passing and head.passing:
        return "PASS"
    if not base.passing and not head.passing:
        return "FAIL"
    return "REGRESSION" if base.passing else "FIXED"


def gap_p_value(a: Rate, b: Rate) -> float:
    """Two-sided Fisher's exact test: how likely two sides with one true pass
    rate are to land at least this far apart."""
    passes = a.passes + b.passes
    # Ways to spread the passes with x of them on side a, as exact integers.
    ways = {x: comb(a.counted, x) * comb(b.counted, passes - x)
            for x in range(max(0, passes - b.counted), min(passes, a.counted) + 1)}
    observed = ways[a.passes]
    return sum(w for w in ways.values() if w <= observed) / sum(ways.values())


def confirmed_status(base: Rate, head: Rate) -> str:
    """status() over a confirmed case's combined runs, with a REGRESSION or
    FIXED whose gap noise could produce scored UNSTABLE instead."""
    scored = status(base, head)
    if scored in CONFIRM_STATUSES and gap_p_value(base, head) >= CONFIRM_ALPHA:
        return "UNSTABLE"
    return scored


def exit_code(statuses: Iterable[str]) -> int:
    return 1 if "REGRESSION" in statuses else 0


@dataclass(frozen=True)
class Row:
    """A case's rates over all its runs. `initial` is the status the main
    pass gave a case that was then confirmed; None for every other case."""

    case_id: str
    base: Rate
    head: Rate
    initial: str | None = None

    @property
    def status(self) -> str:
        return (confirmed_status if self.rechecked else status)(self.base, self.head)

    @property
    def rechecked(self) -> bool:
        """Confirmation runs happened; they may have changed the status."""
        return self.initial is not None


# A case the main pass scores REGRESSION or FIXED gets this many more runs
# per side and is rescored on all of them: at 3 runs, a case near the pass line
# flips on noise. Crossing the line again is not enough, since identical sides
# do that too; the gap must also reach this p-value. With 3 + 10 runs, identical
# sides end up REGRESSION or FIXED about 0.2% of the time at worst.
CONFIRM_STATUSES = ("REGRESSION", "FIXED")
CONFIRM_RUNS = 10
CONFIRM_ALPHA = 0.01


# --- Report -----------------------------------------------------------------

NOTABLE = ("REGRESSION", "FIXED", "UNSTABLE", "INCONCLUSIVE")
STATUSES = (*NOTABLE, "PASS", "FAIL")
TIERS = (("routing/", "Routing"), ("behavior/", "Behavior"))


def render_report(
    rows: Sequence[Row], *, base_sha: str, base_ref: str, head_sha: str, dirty: bool,
    model: str, runs: int, plugins: Sequence[str] = (),
) -> str:
    """The markdown report: summary, notable cases, a table per tier, marker.

    Notable cases are the REGRESSION, FIXED, UNSTABLE, and INCONCLUSIVE ones,
    then any confirmed case whose extra runs scored it something else.
    """
    head = head_sha[:12] + ("-dirty" if dirty else "")
    counts = {s: sum(r.status == s for r in rows) for s in STATUSES}
    confirmed = sum(r.rechecked for r in rows)
    reruns = (f" ({confirmed} flagged {'case' if confirmed == 1 else 'cases'} re-run "
              f"{CONFIRM_RUNS} more times per side)") if confirmed else ""
    lines = [
        "## Eval report",
        "",
        f"{len(rows)} cases, {runs} runs per case per side{reruns}, base `{base_ref}` "
        f"(`{base_sha[:12]}`) vs head `{head}`: "
        + " · ".join(f"{counts[s]} {s}" for s in STATUSES),
        "",
    ]
    notable = [r for s in NOTABLE for r in rows if r.status == s]
    notable += [r for r in rows if r.rechecked and r.status not in NOTABLE]
    lines += [f"- {r.status} `{r.case_id}`: base {r.base}; head {r.head}{_confirmation(r)}"
              for r in notable] or ["No regressions, fixes, unstable, or inconclusive cases."]
    if plugins:
        lines += ["", f"> Isolation warning: init listed plugins ({', '.join(plugins)}); "
                      "they may have competed with the suite. Add a builtin one to "
                      "BUILTIN_PLUGINS in scripts/eval_claude.py."]
    for prefix, title in TIERS:
        tier = [r for r in rows if r.case_id.startswith(prefix)]
        if not tier:
            continue
        lines += ["", f"### {title}", "", "| Case | Base | Head | Status |", "|---|---|---|---|"]
        lines += [f"| `{r.case_id}` | {r.base} | {r.head} | {r.status} |" for r in tier]
    lines += ["", f"<!-- evals: base={base_sha[:12]} head={head} model={model} runs={runs} -->", ""]
    return "\n".join(lines)


def findings_of(
    cases: Sequence[Case], rows: Sequence[Row], outcomes: Sequence[Outcome], *,
    base_sha: str, base_ref: str, head_sha: str, dirty: bool, model: str, runs: int,
    plugins: Sequence[str],
) -> dict:
    """The --findings data: each case that needs triage (neither PASS nor
    FIXED) with every run on both sides, base first then by run number,
    confirmation runs included."""
    by_id = {c.id: c for c in cases}
    found = []
    for row in rows:
        if row.status in ("PASS", "FIXED"):
            continue
        case = by_id[row.case_id]
        routing = isinstance(case, RoutingCase)
        case_runs = sorted((o for o in outcomes if o.case_id == case.id),
                           key=lambda o: (o.side != "base", o.n))
        found.append({
            "id": case.id,
            "tier": case.id.split("/", 1)[0],
            "status": row.status,
            "base": str(row.base),
            "head": str(row.head),
            "prompt": case.prompt,
            "targets": sorted(case.targets) if routing else None,
            "asserts": None if routing else list(case.asserts),
            "case_file": "evals/routing.yaml" if routing
                         else f"evals/behavior/{case.id.removeprefix('behavior/')}/case.yaml",
            "runs": [_run_finding(o) for o in case_runs],
        })
    return {
        "base": {"ref": base_ref, "sha": base_sha},
        "head": {"sha": head_sha, "dirty": dirty},
        "model": model, "runs": runs, "plugins": list(plugins),
        "cases": found,
    }


def _run_finding(outcome: Outcome) -> dict:
    evidence = outcome.evidence
    return {
        "side": outcome.side, "n": outcome.n, "passed": outcome.verdict.passed,
        "counted": outcome.verdict.counted, "detail": outcome.verdict.detail,
        "plugins": list(outcome.plugins),
        "evidence": None if evidence is None else {
            "routes": list(evidence.routes), "calls": list(evidence.calls),
            "final_text": evidence.final_text,
        },
    }


def _confirmation(row: Row) -> str:
    if not row.rechecked:
        return ""
    if row.status == row.initial:
        return f" (p={gap_p_value(row.base, row.head):.2g}; confirmed by {CONFIRM_RUNS} more runs per side)"
    if row.status == "UNSTABLE":
        return (f" (first scored {row.initial}; p={gap_p_value(row.base, row.head):.2g} after "
                f"{CONFIRM_RUNS} more runs per side, a gap noise can produce)")
    return f" (first scored {row.initial}; {CONFIRM_RUNS} more runs per side did not confirm it)"


# --- Running the cases ------------------------------------------------------


EVIDENCE_CALLS = 40
SUBJECT_CHARS = 200  # a Write's subject is its whole input
TEXT_CHARS = 2000


@dataclass(frozen=True)
class RunEvidence:
    """What a run did, capped for a findings file: the routes, the first
    EVIDENCE_CALLS tool calls as `name: subject`, and the final text. A routing
    run keeps main-thread calls only; a behavior run keeps subagent and fork
    calls too, tagged `[sub]`, since its assertions judge every call."""

    routes: tuple[str, ...]
    calls: tuple[str, ...]
    final_text: str

    @classmethod
    def of(cls, result: RunResult, *, subagents: bool) -> RunEvidence:
        kept = (c for c in result.tool_calls if subagents or c.parent_tool_use_id is None)
        calls = tuple(f"{'[sub] ' if c.parent_tool_use_id else ''}{c.name}: "
                      f"{_call_subject(c)[:SUBJECT_CHARS]}"
                      for c in islice(kept, EVIDENCE_CALLS))
        return cls(result.routes, calls, result.final_text[:TEXT_CHARS])


@dataclass(frozen=True)
class Outcome:
    """One run's verdict. `n` numbers the run within its case and side;
    `evidence` is None for an error run."""

    case_id: str
    side: str
    verdict: Verdict
    plugins: tuple[str, ...]
    model: str
    n: int = 0
    evidence: RunEvidence | None = None


def run_one(case: Case, side: Side, auth: Mapping[str, str], model: str | None,
            n: int) -> Outcome:
    """One run of `case` against `side` in a fresh scratch dir, judged and
    cleaned up. A routing run starts in its fixture's repo when it has one,
    else in an empty directory.

    An exception from the run (fixture setup, parsing, an assertion) comes
    back as an uncounted error outcome naming it, so one bad run cannot abort
    the others or the report. Interrupted still propagates.
    """
    scratch = Path(tempfile.mkdtemp(prefix="evals-run-"))
    try:
        env = child_env(side.config, side.home, auth)
        if isinstance(case, BehaviorCase):
            prepare_fixture(case.fixture, scratch, case.stage)
            cmd = claude_command(case.prompt, allowed_tools=case.allowed_tools, model=model)
            result = run_claude(cmd, env, scratch, case.timeout, route_window=None)
        else:
            if case.fixture is not None:
                prepare_fixture(case.fixture, scratch, stage=False)
            cmd = claude_command(case.prompt, model=model)
            result = run_claude(cmd, env, scratch, ROUTING_TIMEOUT, route_window=ROUTE_WINDOW)
        verdict = judge(case, result, scratch, assertion_env(side.config, side.home))
        evidence = (RunEvidence.of(result, subagents=isinstance(case, BehaviorCase))
                    if verdict.counted else None)
        return Outcome(case.id, side.name, verdict, result.plugins, result.model, n, evidence)
    except Interrupted:
        raise
    except Exception as err:
        verdict = Verdict(False, False, f"error: {type(err).__name__}: {str(err)[:200]}")
        return Outcome(case.id, side.name, verdict, (), "", n)
    finally:
        remove_tree(scratch)


def run_all(cases: Sequence[Case], sides: Sides, auth: Mapping[str, str], model: str | None,
            runs: int, jobs: int, first_run: int = 1) -> list[Outcome]:
    """Every (case, side, run) through a pool of `jobs` workers, base and head
    interleaved so both meet the same rate limits. Progress goes to stderr,
    numbering each case's runs from `first_run`."""
    work = [(case, side, n) for case in cases for n in range(first_run, first_run + runs)
            for side in (sides.base, sides.head)]
    outcomes = []
    pool = ThreadPoolExecutor(max_workers=jobs)
    try:
        futures = {pool.submit(run_one, case, side, auth, model, n): (case, side, n)
                   for case, side, n in work}
        for done, future in enumerate(as_completed(futures), 1):
            case, side, n = futures[future]
            outcome = future.result()
            outcomes.append(outcome)
            verdict = outcome.verdict
            mark = "pass" if verdict.passed else "fail" if verdict.counted else "error"
            print(f"[{done}/{len(work)}] {side.name} {case.id} #{n}: {mark} ({verdict.detail})",
                  file=sys.stderr)
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    return outcomes


def rows_of(cases: Sequence[Case], outcomes: Sequence[Outcome]) -> list[Row]:
    def rate(case_id: str, side: str) -> Rate:
        return Rate.of(o.verdict for o in outcomes if o.case_id == case_id and o.side == side)
    return [Row(c.id, rate(c.id, "base"), rate(c.id, "head")) for c in cases]


def evaluate(cases: Sequence[Case], sides: Sides, auth: Mapping[str, str], model: str | None,
             runs: int, jobs: int) -> tuple[list[Row], list[Outcome]]:
    """Run every case `runs` times per side, then confirm: each case scored
    REGRESSION or FIXED runs CONFIRM_RUNS more times per side through the
    same pool and is rescored on all its runs. Returns the rows and every
    outcome."""
    outcomes = run_all(cases, sides, auth, model, runs, jobs)
    initial = {row.case_id: row.status for row in rows_of(cases, outcomes)}
    flagged = [c for c in cases if initial[c.id] in CONFIRM_STATUSES]
    if flagged:
        print(f"run-evals: confirming {len(flagged)} REGRESSION/FIXED cases with "
              f"{CONFIRM_RUNS} more runs per side", file=sys.stderr)
        outcomes += run_all(flagged, sides, auth, model, CONFIRM_RUNS, jobs, first_run=runs + 1)
    confirmed = {c.id for c in flagged}
    rows = [replace(row, initial=initial[row.case_id]) if row.case_id in confirmed else row
            for row in rows_of(cases, outcomes)]
    return rows, outcomes


# --- Entry point ------------------------------------------------------------


def suite_root() -> Path:
    return Path(git(Path(__file__).resolve().parent, "rev-parse", "--show-toplevel"))


def head_revision(head: Path) -> tuple[str, bool]:
    """HEAD's sha, and whether the working tree differs from it (untracked
    files included: a new command file is loaded without being committed)."""
    return git(head, "rev-parse", "HEAD"), bool(git(head, "status", "--porcelain"))


# Each one stops the runner. Runs start their own session, so a signal sent
# to the runner reaches its claude children only through this handler.
STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


def raise_interrupt(signum: int, frame: object) -> None:
    """Stop the claude process groups, then unwind through cleanup."""
    _stopping.set()
    kill_live_runs()
    raise KeyboardInterrupt


def install_stop_handlers() -> None:
    for signum in STOP_SIGNALS:
        signal.signal(signum, raise_interrupt)


def write_output(path: Path, text: str) -> None:
    """Write a result file, creating its directory: evals/triage/ is gitignored,
    so it is absent on a fresh clone, and the runs behind it are already spent."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def run(args: argparse.Namespace) -> int:
    head = suite_root()
    try:
        cases = select(load_cases(head), args.only)
        setup = preflight(head, args.base, os.environ, args.env_file)
    except SetupError as err:
        print(f"run-evals: {err}", file=sys.stderr)
        return 2
    head_sha, dirty = head_revision(head)
    print(f"run-evals: {len(cases)} cases x {args.runs} runs x 2 sides, {args.jobs} jobs; "
          f"base {args.base} ({setup.base_sha[:12]})", file=sys.stderr)
    with eval_sides(head, setup.base_sha) as sides:
        rows, outcomes = evaluate(cases, sides, setup.auth, args.model, args.runs, args.jobs)
    header = dict(
        base_sha=setup.base_sha, base_ref=args.base, head_sha=head_sha, dirty=dirty,
        model=next((o.model for o in outcomes if o.model), args.model or "unknown"),
        runs=args.runs, plugins=sorted({p for o in outcomes for p in o.plugins}),
    )
    report = render_report(rows, **header)
    if args.out:
        write_output(Path(args.out), report)
        print(f"run-evals: report written to {args.out}", file=sys.stderr)
    else:
        sys.stdout.write(report)
    if args.findings:
        findings = findings_of(cases, rows, outcomes, **header)
        write_output(Path(args.findings), json.dumps(findings, indent=2))
        print(f"run-evals: findings written to {args.findings}", file=sys.stderr)
    return exit_code(r.status for r in rows)


def positive_int(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, not {value}")
    return value


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__.splitlines()[0],
        epilog="Case ids: routing/<target> (repeats numbered, e.g. routing/none-1) "
               "and behavior/<dir>.",
    )
    parser.add_argument("--base", default="main", help="ref to compare against (default: main)")
    parser.add_argument("--runs", type=positive_int, default=3,
                        help="runs per case per side (default: 3)")
    parser.add_argument("--jobs", type=positive_int, default=4,
                        help="claude processes at once (default: 4)")
    parser.add_argument("--model", help="model for every run (default: the config's)")
    parser.add_argument("--only", metavar="GLOB", help="run only the case ids matching GLOB")
    parser.add_argument("--out", metavar="FILE", help="write the report here, not to stdout")
    parser.add_argument("--findings", metavar="FILE",
                        help="also write the runs and evidence of each case that is neither PASS nor FIXED here, as JSON (directory created if needed)")
    parser.add_argument("--env-file", type=Path, metavar="FILE",
                        help="dotenv file holding the auth variable (default: <suite root>/.env)")
    args = parser.parse_args()
    install_stop_handlers()
    try:
        return run(args)
    except KeyboardInterrupt:
        print("run-evals: interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
