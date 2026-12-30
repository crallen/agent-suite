#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml"]
# ///
"""Run the routing and behavior evals against a base ref and the working tree.

Each invocation gets an isolated harness configuration built from its side's
suite, so the same prompts run once against `--base` (a detached worktree) and
once against this working tree, uncommitted edits included.

    scripts/run-evals.py                          affected harnesses against main, 3 runs each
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
looks for. Exit status: 2 on a setup problem or unexpected coverage loss, 1
when any case is a REGRESSION after confirmation, 0 otherwise.

Claude uses CLAUDE_CODE_OAUTH_TOKEN or ANTHROPIC_API_KEY. Codex uses ChatGPT sign-in by default or CODEX_API_KEY with --codex-auth api-key.
Environment values take precedence over --env-file (default: <suite root>/.env).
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
from eval_harness import EventParser, Harness, Invocation, Options, RunResult, ToolCall
from eval_codex import CodexHarness
from eval_selection import affected_harnesses

# Grace period between SIGTERM and SIGKILL for a harness process group.
KILL_GRACE_SECONDS = 5


class SetupError(Exception):
    """A preflight check failed; the message says how to fix it."""


# --- Preflight --------------------------------------------------------------


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


@dataclass(frozen=True)
class Plan:
    harness: Harness
    options: Options
    cases: list[Case]  # runnable cases only
    reasons: list[str]
    unsupported: dict[str, str]
    excluded: dict[str, str]
    version: str = ""


@dataclass(frozen=True)
class Setup:
    base_sha: str
    plans: dict[str, Plan]
    problems: list[str]


def resolve_base(head: Path, base_ref: str) -> str:
    try:
        base_sha = git(head, "rev-parse", "--verify", "--end-of-options", f"{base_ref}^{{commit}}")
    except subprocess.CalledProcessError:
        raise SetupError(
            f"--base {base_ref} does not resolve to a commit. Fetch it "
            f"(`git fetch origin {base_ref}`) or pass an existing ref."
        ) from None
    return base_sha


def check_harness(harness: Harness, options: Options) -> str:
    """Check prerequisites and record the CLI version without user configuration."""
    harness.preflight(options)
    if isinstance(harness, CodexHarness):
        return harness.version
    with tempfile.TemporaryDirectory() as home:
        return subprocess.check_output(
            ["claude", "--version"], cwd=home, text=True, timeout=10,
            env={"HOME": home, "PATH": os.environ.get("PATH", os.defpath)},
            stderr=subprocess.DEVNULL).strip()


def preflight(head: Path, args: argparse.Namespace, environ: Mapping[str, str]) -> Setup:
    base = resolve_base(head, args.base)
    if args.harness == "auto":
        reasons = affected_harnesses(head, base)
        if not reasons and args.only is None:
            return Setup(base, {}, [])
    else:
        reasons = {name: [f"--harness {args.harness}"] for name in HARNESSES
                   if args.harness in ("all", name)}

    from eval_coverage import validate_coverage

    cases = {name: load_cases(head, name) for name in HARNESSES}
    limits = validate_coverage(head, cases)
    all_cases = [case for group in cases.values() for case in group]
    selected = {case.id for case in select(all_cases, args.only)}
    if not reasons:
        reasons = {name: [f"--only {args.only}"] for name, group in cases.items()
                   if any(c.id in selected for c in group)}
    if args.model and (len(reasons) != 1 or args.claude_model or args.codex_model):
        raise SetupError("--model requires one harness and no harness-specific model option")

    plans = {}
    problems = []
    env_file = args.env_file or head / ".env"
    for name, paths in reasons.items():
        applicable = {c.id: c for c in cases[name] if c.id in selected}
        runnable = [c for c in applicable.values() if c.id not in limits[name]]
        unsupported = {i: limits[name][i] for i in applicable if i in limits[name]}
        excluded = {i: limits[name][i] for i in sorted(selected - applicable.keys())}
        auth = {}
        if name == "claude":
            harness = ClaudeHarness()
            if runnable:
                auth = resolve_auth(environ, env_file) or {}
            options = Options(args.model or args.claude_model, auth=auth)
        else:
            subscription = args.codex_auth == "subscription"
            home = Path(environ.get("CODEX_HOME") or Path.home() / ".codex").absolute()
            harness = CodexHarness(home if subscription else None)
            if runnable and not subscription:
                key = environ.get("CODEX_API_KEY") or load_env(env_file).get("CODEX_API_KEY")
                if key:
                    auth = {"CODEX_API_KEY": key}
            options = Options(args.model or args.codex_model, args.codex_effort, auth)
        version = ""
        if runnable:
            try:
                version = check_harness(harness, options)
            except (ValueError, OSError, subprocess.SubprocessError) as err:
                problems.append(f"{name}: {err}")
        plans[name] = Plan(harness, options, runnable, paths, unsupported, excluded, version)
    return Setup(base, plans, problems)


def show_plan(setup: Setup, runs: int) -> None:
    for name, plan in setup.plans.items():
        print(f"{name} ({', '.join(plan.reasons)}): model={plan.options.model or 'default'}, "
              f"effort={plan.options.effort or 'default'}")
        for case in plan.cases:
            print(f"  {case.id}")
        for status, group in (("UNSUPPORTED", plan.unsupported), ("N/A", plan.excluded)):
            for case_id, reason in group.items():
                print(f"  {case_id} {status}: {reason}")
    pairs = sum(len(p.cases) for p in setup.plans.values())
    print(f"{pairs * runs * 2} initial calls, up to "
          f"{pairs * CONFIRM_RUNS * 2} potential confirmation calls")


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
    name: str
    root: Path


@dataclass(frozen=True)
class Sides:
    base: Side
    head: Side


@contextmanager
def eval_sides(head: Path, setup: Setup) -> Iterator[Sides]:
    """Yield both sides; remove their directories and the base worktree on exit."""
    git(head, "worktree", "prune")
    with base_worktree(head, setup.base_sha) as base_root:
        # Reject an invalid revision before spending any calls on the other side.
        for plan in setup.plans.values():
            if plan.cases:
                for root in (base_root, head):
                    with plan.harness.prepare(root):
                        pass
        yield Sides(Side("base", base_root), Side("head", head))


# Each invocation starts a new session. Forward stop signals to its process group.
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
        pass
    # A child can outlive its group leader and keep a pipe open.
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def kill_live_runs() -> None:
    with _live_lock:
        procs = list(_live)
    for proc in procs:
        _kill_group(proc)


@contextmanager
def live_process(invocation: Invocation, scratch: Path, timeout: float, *,
                 stderr: int = subprocess.DEVNULL) -> Iterator[tuple[subprocess.Popen, threading.Event]]:
    # Started under the lock, so a stop signal either sees this process in _live
    # or is seen here before it starts.
    with _live_lock:
        if _stopping.is_set():
            raise Interrupted
        proc = subprocess.Popen(
            invocation.argv, cwd=scratch, env=invocation.env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=stderr, text=True,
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
        yield proc, timed_out
    finally:
        timer.cancel()
        _kill_group(proc)
        proc.wait()
        proc.stdout.close()
        if proc.stderr:
            proc.stderr.close()
        with _live_lock:
            _live.discard(proc)


def run_process(invocation: Invocation, scratch: Path, timeout: float,
                stream: EventParser, secrets: Iterable[str] = ()) -> RunResult:
    """Stop at the adapter's routing boundary or the invocation timeout."""
    with live_process(invocation, scratch, timeout) as (proc, timed_out):
        for line in proc.stdout:
            if stream.feed(redact(line, secrets)):
                break
    return stream.finish(proc.returncode, timed_out.is_set())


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
            grants = tuple(tools) if name == "claude" else ()
            if name == "claude" and "allowed_tools" not in data and "allowed_tools" not in override:
                grants = None
            effective.update(asserts=tuple(shared + extra), allowed_tools=grants)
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
    excluded = ("GIT_", "CLAUDE", "CODEX", "ANTHROPIC_", "OPENAI_")
    env = {k: v for k, v in os.environ.items() if not k.startswith(excluded)}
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
    if _first_action(result, spec):
        return None
    _capabilities(result).require(spec.partition(":")[0])
    return f"action_called: no {spec} action"


def _check_action_not_called(spec: list, result: RunResult, scratch: Path,
                             env: Mapping[str, str]) -> str | None:
    called = [matcher for matcher in spec if _first_action(result, matcher)]
    if called:
        return f"action_not_called: {', '.join(called)} called"
    _capabilities(result).require(*(matcher.partition(":")[0] for matcher in spec))
    return None


def _check_order(spec: dict, result: RunResult, scratch: Path, env: Mapping[str, str]) -> str | None:
    tool, _, pattern = spec["first"].partition(":")
    if tool in ACTION_KINDS:
        first_action = _first_action(result, spec["first"])
        before_action = _first_action(result, spec["before"])
        # The earliest confirmed match settles the order only if the
        # opposite action could not have happened unseen before it.
        before_kind = spec["before"].partition(":")[0]
        if first_action is None:
            _capabilities(result).require(tool, through=before_action.sequence if before_action else None)
            return f"order: no {spec['first']} action"
        if before_action is not None and not first_action.precedes(before_action):
            _capabilities(result).require(tool, through=before_action.sequence)
            return f"order: {spec['before']} came before {spec['first']}"
        _capabilities(result).require(before_kind, through=first_action.sequence)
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
    invocation = Invocation(("/bin/sh", "-c", command), env)
    with live_process(invocation, scratch, SHELL_ASSERT_TIMEOUT,
                      stderr=subprocess.PIPE) as (proc, timed_out):
        stdout, stderr = proc.communicate()
    if timed_out.is_set():
        return "", f"shell `{command}` timed out"
    if proc.returncode != 0:
        return stdout, f"shell `{command}` exited {proc.returncode}: {stderr.strip()[:200]!r}"
    return stdout, None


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
            if case.targets and not passed and not _capabilities(result).complete_routing:
                _capabilities(result).require("skill_load")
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
        verdicts = [v for v in verdicts if not v.unsupported]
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
    # Only executed rows reach here. Inventory exclusions are expected.
    statuses = set(statuses)
    if "UNSUPPORTED" in statuses:
        return 2
    return 1 if "REGRESSION" in statuses else 0


@dataclass(frozen=True)
class Row:
    """A case's rates over all its runs. `initial` is the status the main
    pass gave a case that was then confirmed; None for every other case."""

    case_id: str
    base: Rate
    head: Rate
    initial: str | None = None
    unsupported: str | None = None

    @property
    def status(self) -> str:
        if self.unsupported is not None:
            return "UNSUPPORTED"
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

REPORT_VERSION = 2
NOTABLE = ("REGRESSION", "FIXED", "UNSTABLE", "INCONCLUSIVE")
STATUSES = (*NOTABLE, "PASS", "FAIL")
TIERS = (("routing/", "Routing"), ("behavior/", "Behavior"))


def comparisons(results: Results, plans: Mapping[str, Plan]) -> dict[str, str]:
    """Shared IDs have equivalent intent by the validated coverage inventory."""
    if len(results) < 2:
        return {}
    claude, codex = ({r.case_id: r for r in results[name][0]} for name in HARNESSES)
    ids = set(claude) | set(codex)
    for plan in plans.values():
        ids.update(plan.unsupported)
        ids.update(plan.excluded)
    labels = {}
    for key in sorted(ids):
        a, b = claude.get(key), codex.get(key)
        if not a or not b or a.unsupported is not None or b.unsupported is not None:
            labels[key] = "NOT COMPARABLE"
        elif {a.status, b.status} & {"UNSTABLE", "INCONCLUSIVE"}:
            labels[key] = "UNCERTAIN"
        elif a.head.passing == b.head.passing:
            labels[key] = "ALIGNED" if a.head.passing else "SHARED GAP"
        else:
            labels[key] = "CODEX GAP" if a.head.passing else "CLAUDE GAP"
    return labels


@dataclass(frozen=True)
class Report:
    setup: Setup
    results: Results
    base_ref: str
    head_sha: str
    dirty: bool
    runs: int
    full: bool

    def clean(self, text: str) -> str:
        return redact(text, (secret for plan in self.setup.plans.values()
                             for secret in plan.options.auth.values()))

    def metadata(self, name: str) -> dict:
        plan = self.setup.plans[name]
        _, outcomes = self.results[name]
        models = {o.model for o in outcomes if o.model}
        if len(models) > 1:
            raise SetupError(f"{name}: inconsistent models across runs")
        return {
            "model": next(iter(models), plan.options.model or "default"),
            "effort": plan.options.effort or "default",
            "version": plan.version or "unavailable",
            "plugins": sorted({p for o in outcomes for p in o.plugins}),
            "warnings": sorted({w for o in outcomes if o.result for w in o.result.isolation_warnings}),
        }

    def marker(self) -> dict:
        return {
            "version": REPORT_VERSION, "base": self.setup.base_sha, "head": self.head_sha,
            "dirty": self.dirty, "runs": self.runs,
            "full": self.full and all(r.unsupported is None
                                      for rows, _ in self.results.values() for r in rows),
            "harnesses": {name: self.clean(self.metadata(name)["model"]) for name in self.results},
        }


def render_report(report: Report) -> str:
    head = report.head_sha[:12] + ("-dirty" if report.dirty else "")
    marker = report.marker()
    scope = "full" if marker["full"] else "partial"
    lines = ["## Eval report", "",
             f"Base `{report.base_ref}` (`{report.setup.base_sha[:12]}`) vs head `{head}`, "
             f"{report.runs} runs per case per side, {scope} selection."]
    tables = []
    for name, (rows, outcomes) in report.results.items():
        plan = report.setup.plans[name]
        meta = report.metadata(name)
        missing = {**plan.unsupported, **{r.case_id: r.unsupported for r in rows
                                         if r.unsupported is not None}}
        counts = {s: sum(r.status == s for r in rows) for s in STATUSES}
        counts.update({"UNSUPPORTED": len(missing), "N/A": len(plan.excluded)})
        confirmed = sum(r.rechecked for r in rows)
        lines += ["", f"### {name}", "",
                  f"CLI {meta['version']}, model `{meta['model']}`, effort {meta['effort']}",
                  "", " · ".join(f"{n} {s}" for s, n in counts.items()), ""]
        if confirmed:
            noun = "case" if confirmed == 1 else "cases"
            lines.append(f"{confirmed} flagged {noun} re-run {CONFIRM_RUNS} more times per side")
        notable = [r for s in NOTABLE for r in rows if r.status == s]
        notable += [r for r in rows if r.rechecked and r.status in ("PASS", "FAIL")]
        lines += [f"- {r.status} `{r.case_id}`: base {r.base}; head {r.head}{_confirmation(r)}"
                  for r in notable]
        errors = [o for o in outcomes if not o.verdict.counted and not o.verdict.unsupported]
        if errors:
            noun = "error" if len(errors) == 1 else "errors"
            lines.append(f"- {len(errors)} infrastructure {noun}. First example "
                         f"`{errors[0].case_id}` {errors[0].side} {errors[0].verdict.detail[:200]}")
        if meta["plugins"]:
            lines.append(f"> Isolation warning: init listed plugins ({', '.join(meta['plugins'])})")
        for warning in meta["warnings"][:5]:
            lines.append(f"> Isolation warning: {warning[:200]}")
        if len(meta["warnings"]) > 5:
            lines.append(f"> {len(meta['warnings']) - 5} more isolation warnings omitted.")
        gaps = (("UNSUPPORTED", missing), ("N/A", plan.excluded))
        for label, reasons in gaps:
            lines += [f"- {label} `{key}` {reason}" for key, reason in sorted(reasons.items())]
        for prefix, title in TIERS:
            tier = [f"| `{r.case_id}` | {r.base} | {r.head} | {r.status} |"
                    for r in rows if r.case_id.startswith(prefix) and r.unsupported is None]
            for label, reasons in gaps:
                tier.extend(f"| `{key}` | — | — | {label} |"
                            for key in sorted(reasons) if key.startswith(prefix))
            if tier:
                tables += ["", f"<details><summary>{name} {title}</summary>", "",
                           "| Case | Base | Head | Status |", "|---|---|---|---|"]
                tables += tier
                tables += ["", "</details>"]
    labels = comparisons(report.results, report.setup.plans)
    if labels:
        lines += ["", "### Head comparison", ""]
        for label in ("CODEX GAP", "CLAUDE GAP", "SHARED GAP", "UNCERTAIN", "NOT COMPARABLE", "ALIGNED"):
            keys = [f"`{k}`" for k, v in labels.items() if v == label]
            if keys:
                lines.append(f"- {len(keys)} {label} " + (", ".join(keys) if label != "ALIGNED" else ""))
    body = report.clean("\n".join(lines + tables)).replace("<!--", "&lt;!--")
    payload = json.dumps(marker, separators=(",", ":")).replace("<", "\\u003c").replace(">", "\\u003e")
    return f"{body}\n\n<!-- evals: {payload} -->\n"


def findings_of(report: Report) -> dict:
    """Keep the Claude triage view separate from the complete, versioned evidence."""
    data = {
        "version": REPORT_VERSION, "base": {"ref": report.base_ref, "sha": report.setup.base_sha},
        "head": {"sha": report.head_sha, "dirty": report.dirty},
        "runs": report.runs, "full": report.marker()["full"], "harnesses": {},
    }
    if len(report.results) > 1:
        data["comparisons"] = comparisons(report.results, report.setup.plans)
    for name, (rows, outcomes) in report.results.items():
        plan = report.setup.plans[name]
        meta = report.metadata(name)
        data["harnesses"][name] = {
            **meta, "excluded": plan.excluded, "unsupported": plan.unsupported,
            "cases": _case_findings(plan.cases, rows, outcomes),
        }
        if name == "claude":
            data.update(model=meta["model"], plugins=meta["plugins"],
                        cases=_case_findings(plan.cases, rows, outcomes, legacy=True))

    # Redact before JSON escaping, including strings decoded from native events.
    def clean(value):
        if isinstance(value, str):
            return report.clean(value)
        if isinstance(value, dict):
            return {clean(k): clean(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [clean(v) for v in value]
        return value

    return clean(data)


def _case_findings(cases: Sequence[Case], rows: Sequence[Row], outcomes: Sequence[Outcome],
                   *, legacy: bool = False) -> list[dict]:
    by_id = {c.id: c for c in cases}
    found = []
    for row in rows:
        if legacy and row.status in ("PASS", "FIXED", "UNSUPPORTED"):
            continue
        case = by_id[row.case_id]
        routing = isinstance(case, RoutingCase)
        case_runs = sorted((o for o in outcomes if o.case_id == case.id),
                           key=lambda o: (o.side != "base", o.n))
        found.append({
            "id": case.id,
            "tier": case.id.split("/", 1)[0],
            "status": row.status,
            "base": str(row.base) if row.unsupported is None else None,
            "head": str(row.head) if row.unsupported is None else None,
            "prompt": case.prompt,
            "targets": sorted(case.targets) if routing else None,
            "asserts": None if routing else list(case.asserts),
            "case_file": "evals/routing.yaml" if routing
                         else f"evals/behavior/{case.id.removeprefix('behavior/')}/case.yaml",
            "runs": [_run_finding(o, legacy) for o in case_runs],
        })
        if not legacy:
            found[-1].update(
                permissions=case.permissions,
                fixture=os.path.relpath(case.fixture, suite_root()) if case.fixture else None,
                timeout=ROUTING_TIMEOUT if routing else case.timeout,
                stage=False if routing else case.stage,
                allowed_tools=[] if routing else list(case.allowed_tools or ()),
                unsupported=row.unsupported,
                confirmation={"initial": row.initial, "status": row.status,
                              "p_value": gap_p_value(row.base, row.head)} if row.rechecked else None,
            )
    return found


def _run_finding(outcome: Outcome, legacy: bool) -> dict:
    evidence = outcome.evidence
    run = {
        "side": outcome.side, "n": outcome.n, "passed": outcome.verdict.passed,
        "counted": outcome.verdict.counted, "detail": outcome.verdict.detail,
        "plugins": list(outcome.plugins),
        "evidence": None if evidence is None else {
            "routes": list(evidence.routes), "calls": list(evidence.calls),
            "final_text": evidence.final_text,
        },
    }
    if not legacy:
        result = outcome.result
        run["unsupported"] = outcome.verdict.unsupported
        if result:
            run.update(
                actions=[{"kind": a.kind, "subject": a.subject, "sequence": a.sequence,
                          "native_type": a.native_type, "parent_tool_use_id": a.parent_tool_use_id}
                         for a in result.actions],
                routes=result.routes, final_text=result.final_text,
                error_class=result.error_class, stop=result.stop, exit_status=result.exit_status,
                system_skills=result.system_skills, isolation_warnings=result.isolation_warnings,
                capabilities={"actions": sorted(result.capabilities.actions),
                              "gaps": dict(result.capabilities.gaps),
                              "complete_routing": result.capabilities.complete_routing,
                              "native_tools": result.capabilities.native_tools,
                              "permissions": sorted(result.capabilities.permissions)},
            )
    return run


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
        kept = (c for c in result.tool_calls
                if c.name not in ("command_execution", "file_change")
                and (subagents or c.parent_tool_use_id is None))
        calls = tuple(f"{'[sub] ' if c.parent_tool_use_id else ''}{c.name}: "
                      f"{_call_subject(c)[:SUBJECT_CHARS]}"
                      for c in islice(kept, EVIDENCE_CALLS))
        return cls(result.routes, calls, result.final_text[:TEXT_CHARS])


@dataclass(frozen=True)
class Outcome:
    """One numbered run. Legacy evidence is capped and omitted for errors.
    The parser result retains normalized actions and runtime capabilities."""

    case_id: str
    side: str
    verdict: Verdict
    plugins: tuple[str, ...]
    model: str
    n: int = 0
    evidence: RunEvidence | None = None
    result: RunResult | None = None


def redact(text: str, secrets: Iterable[str]) -> str:
    for value in secrets:
        if value:
            text = text.replace(value, "<REDACTED>")
    return text


def run_one(case: Case, side: Side, plan: Plan, n: int) -> Outcome:
    """One invocation owns all mutable state, including the adapter's home."""
    if _stopping.is_set():
        raise Interrupted
    harness = plan.harness
    secrets = plan.options.auth.values()
    try:
        with tempfile.TemporaryDirectory(prefix="evals-run-") as tmp, \
                harness.prepare(side.root) as config:
            scratch = Path(tmp)
            behavior = isinstance(case, BehaviorCase)
            if behavior or case.fixture is not None:
                prepare_fixture(case.fixture, scratch, case.stage if behavior else False)
            invocation = harness.command(case, config, plan.options)
            parser = (harness.parser(case, config=config, fixture=scratch)
                      if isinstance(harness, CodexHarness) else harness.parser(case))
            result = run_process(invocation, scratch, case.timeout if behavior else ROUTING_TIMEOUT,
                                 parser, secrets)
            if isinstance(harness, CodexHarness) and harness.login_home is not None:
                (config.config / "auth.json").unlink(missing_ok=True)
            env = {k: v for k, v in invocation.env.items() if k not in plan.options.auth}
            verdict = judge(case, result, scratch, env)
            verdict = replace(verdict, detail=redact(verdict.detail, secrets))
            evidence = RunEvidence.of(result, subagents=behavior) if verdict.counted else None
            return Outcome(case.id, side.name, verdict, result.plugins, result.model, n,
                           evidence, result)
    except Interrupted:
        raise
    except UnsupportedAssertion as err:
        verdict = err.verdict()
    except Exception as err:
        detail = redact(str(err), secrets)
        verdict = Verdict(False, False, f"error: {type(err).__name__}: {detail[:200]}")
    return Outcome(case.id, side.name, verdict, (), "", n)


def run_all(plans: Mapping[str, Plan], sides: Sides, runs: int, jobs: int,
            first_run: int = 1) -> dict[str, list[Outcome]]:
    """One global pool for all harnesses, interleaving base and head."""
    outcomes = {name: [] for name in plans}
    pool = ThreadPoolExecutor(max_workers=jobs)
    try:
        futures = {pool.submit(run_one, case, side, plan, n): name
                   for name, plan in plans.items() for case in plan.cases
                   for n in range(first_run, first_run + runs) for side in (sides.base, sides.head)}
        for done, future in enumerate(as_completed(futures), 1):
            name = futures[future]
            outcome = future.result()
            outcomes[name].append(outcome)
            verdict = outcome.verdict
            mark = "pass" if verdict.passed else "fail" if verdict.counted else "error"
            if verdict.unsupported:
                mark = "unsupported"
            print(f"[{done}/{len(futures)}] {name} {outcome.side} {outcome.case_id} "
                  f"#{outcome.n}: {mark} ({verdict.detail})", file=sys.stderr)
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    return outcomes


def rows_of(cases: Sequence[Case], outcomes: Sequence[Outcome]) -> list[Row]:
    def rate(case_id: str, side: str) -> Rate:
        return Rate.of(o.verdict for o in outcomes if o.case_id == case_id and o.side == side)
    missing = {o.case_id: o.verdict.detail for o in outcomes if o.verdict.unsupported}
    return [Row(c.id, rate(c.id, "base"), rate(c.id, "head"), unsupported=missing.get(c.id))
            for c in cases]


Results = dict[str, tuple[list[Row], list[Outcome]]]


def evaluate(plans: Mapping[str, Plan], sides: Sides, runs: int,
             jobs: int) -> Results:
    outcomes = run_all(plans, sides, runs, jobs)
    initial = {}
    flagged = {}
    for name, plan in plans.items():
        rows = rows_of(plan.cases, outcomes[name])
        initial[name] = {r.case_id: r.status for r in rows if r.status in CONFIRM_STATUSES}
        if initial[name]:
            flagged[name] = replace(plan, cases=[c for c in plan.cases if c.id in initial[name]])
            print(f"run-evals: confirming {len(initial[name])} REGRESSION/FIXED cases for "
                  f"{name} with {CONFIRM_RUNS} more runs per side", file=sys.stderr)
    if flagged:
        extra = run_all(flagged, sides, CONFIRM_RUNS, jobs, first_run=runs + 1)
        for name, more in extra.items():
            outcomes[name].extend(more)
    results = {}
    for name, plan in plans.items():
        rows = [replace(row, initial=initial[name].get(row.case_id))
                for row in rows_of(plan.cases, outcomes[name])]
        results[name] = rows, outcomes[name]
    return results


# --- Entry point ------------------------------------------------------------


def suite_root() -> Path:
    return Path(git(Path(__file__).resolve().parent, "rev-parse", "--show-toplevel"))


def head_revision(head: Path) -> tuple[str, bool]:
    """HEAD's sha, and whether the working tree differs from it (untracked
    files included: a new command file is loaded without being committed)."""
    return git(head, "rev-parse", "HEAD"), bool(git(head, "status", "--porcelain"))


# Each one stops the runner. Runs start their own session, so a signal sent
# to the runner reaches its harness children only through this handler.
STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


def raise_interrupt(signum: int, frame: object) -> None:
    """Stop the harness process groups, then unwind through cleanup."""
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
    try:
        head = suite_root()
        setup = preflight(head, args, os.environ)
        if not setup.plans:
            print("No affected harnesses and no --only selection.")
            return 0
        if args.dry_run:
            show_plan(setup, args.runs)
        if setup.problems:
            raise SetupError("\n".join(setup.problems))
        if args.dry_run:
            return 0
        return execute(head, args, setup)
    except (SetupError, ValueError, OSError, subprocess.SubprocessError, ImportError) as err:
        print(f"run-evals: {err}", file=sys.stderr)
        return 2


def execute(head: Path, args: argparse.Namespace, setup: Setup) -> int:
    head_sha, dirty = head_revision(head)
    print(f"run-evals: {', '.join(setup.plans)}, {args.runs} runs x 2 sides, {args.jobs} jobs; "
          f"base {args.base} ({setup.base_sha[:12]})", file=sys.stderr)
    with eval_sides(head, setup) as sides:
        results = evaluate(setup.plans, sides, args.runs, args.jobs)
    data = Report(setup, results, args.base, head_sha, dirty, args.runs, args.only is None)
    report = render_report(data)
    if args.out:
        write_output(Path(args.out), report)
        print(f"run-evals: report written to {args.out}", file=sys.stderr)
    else:
        sys.stdout.write(report)
    if args.findings:
        findings = findings_of(data)
        write_output(Path(args.findings), json.dumps(findings, indent=2))
        print(f"run-evals: findings written to {args.findings}", file=sys.stderr)
    return exit_code(r.status for rows, _ in results.values() for r in rows)


def positive_int(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, not {value}")
    return value


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__.splitlines()[0],
        epilog="Case ids: routing/<target> (repeats numbered, e.g. routing/none-1) "
               "and behavior/<dir>.",
    )
    parser.add_argument("--base", default="main", help="ref to compare against (default: main)")
    parser.add_argument("--runs", type=positive_int, default=3,
                        help="runs per case per side (default: 3)")
    parser.add_argument("--jobs", type=positive_int, default=4,
                        help="harness processes at once (default: 4)")
    parser.add_argument("--model", help="model for every run (default: the config's)")
    parser.add_argument("--only", metavar="GLOB", help="run only the case ids matching GLOB")
    parser.add_argument("--out", metavar="FILE", help="write the report here, not to stdout")
    parser.add_argument("--findings", metavar="FILE",
                        help="also write the runs and evidence of each case that is neither PASS nor FIXED here, as JSON (directory created if needed)")
    parser.add_argument("--env-file", type=Path, metavar="FILE",
                        help="dotenv file holding the auth variable (default: <suite root>/.env)")
    parser.add_argument("--harness", choices=("auto", "all", *HARNESSES), default="auto")
    parser.add_argument("--claude-model")
    parser.add_argument("--codex-auth", choices=("subscription", "api-key"), default="subscription",
                        help="use ChatGPT sign-in (default) or explicitly bill CODEX_API_KEY")
    parser.add_argument("--codex-model")
    parser.add_argument("--codex-effort", choices=("none", "minimal", "low", "medium", "high", "xhigh"))
    parser.add_argument("--dry-run", action="store_true", help="show the plan without model calls")
    return parser.parse_args(argv)


def main() -> int:
    args = parse_args()
    install_stop_handlers()
    try:
        return run(args)
    except KeyboardInterrupt:
        print("run-evals: interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
