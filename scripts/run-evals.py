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
import subprocess
import sys
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from functools import partial
from math import isfinite
from pathlib import Path
from typing import get_args

import yaml

from eval_harness import BehaviorCase, Case, Permission, RoutingCase, UnsupportedAssertion, Verdict

from eval_claude import (
    ROUTE_WINDOW, ClaudeHarness, ClaudeParser, assertion_env, build_config, child_env,
    classify, claude_command, load_env, read_stream, resolve_auth,
)
from eval_harness import Harness, Options
from eval_codex import CodexHarness
from eval_sandbox import check_sandbox
from eval_selection import affected_harnesses
from eval_results import (
    DEFAULT_BEHAVIOR_TIMEOUT, HARNESSES, ROUTING_TIMEOUT, Outcome, RunEvidence, SetupError,
    redact,
)
from eval_scoring import CONFIRM_RUNS, CONFIRM_STATUSES, Results, exit_code, rows_of
from eval_reporting import HarnessContext, Report, ReportContext, findings_of, render_report
from eval_assertions import assertion_problem, judge
from eval_execution import (
    Interrupted, install_stop_handlers, raise_if_stopping, run_concurrently,
    run_process,
)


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
    return harness.version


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
                if name == "codex" and any(
                    "shell" in a or isinstance(a.get("prose", {}).get("source"), dict)
                    for case in runnable if isinstance(case, BehaviorCase) for a in case.asserts
                ):
                    check_sandbox()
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


# --- Cases ------------------------------------------------------------------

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
    env = {"PATH": os.defpath}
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


# --- Running the cases ------------------------------------------------------


def run_one(case: Case, side: Side, plan: Plan, n: int) -> Outcome:
    """One invocation owns all mutable state, including the adapter's home."""
    raise_if_stopping()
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
            parser = harness.parser(case, config=config, fixture=scratch)
            result = run_process(invocation, scratch, case.timeout if behavior else ROUTING_TIMEOUT,
                                 parser, secrets)
            if isinstance(harness, CodexHarness) and harness.login_home is not None:
                (config.config / "auth.json").unlink(missing_ok=True)
            verdict = judge(case, result, scratch, {})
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
    runs_of = [(name, case, side, n) for name, plan in plans.items() for case in plan.cases
               for n in range(first_run, first_run + runs) for side in (sides.base, sides.head)]
    outcomes = {name: [] for name in plans}
    finished = 0

    def record(index: int, outcome: Outcome) -> None:
        nonlocal finished
        finished += 1
        name = runs_of[index][0]
        outcomes[name].append(outcome)
        verdict = outcome.verdict
        mark = "pass" if verdict.passed else "fail" if verdict.counted else "error"
        if verdict.unsupported:
            mark = "unsupported"
        print(f"[{finished}/{len(runs_of)}] {name} {outcome.side} {outcome.case_id} "
              f"#{outcome.n}: {mark} ({verdict.detail})", file=sys.stderr)

    run_concurrently([partial(run_one, case, side, plans[name], n)
                      for name, case, side, n in runs_of], jobs, record)
    return outcomes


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


# --- Report context ---------------------------------------------------------


def build_report(setup: Setup, results: Results, root: Path, base_ref: str, head_sha: str,
                 dirty: bool, runs: int, full: bool) -> Report:
    """Hand reporting what it needs from the plans, with auth values reachable
    only through the bound redaction function."""
    secrets = tuple(value for plan in setup.plans.values() for value in plan.options.auth.values())
    harnesses = {name: HarnessContext(plan.cases, plan.unsupported, plan.excluded,
                                      plan.options.model or "", plan.options.effort or "",
                                      plan.version)
                 for name, plan in setup.plans.items()}
    context = ReportContext(base_ref, setup.base_sha, head_sha, dirty, runs, full, harnesses,
                            root, ROUTING_TIMEOUT, lambda text: redact(text, secrets))
    return Report(context, results)


# --- Entry point ------------------------------------------------------------


def suite_root() -> Path:
    return Path(git(Path(__file__).resolve().parent, "rev-parse", "--show-toplevel"))


def head_revision(head: Path) -> tuple[str, bool]:
    """HEAD's sha, and whether the working tree differs from it (untracked
    files included: a new command file is loaded without being committed)."""
    return git(head, "rev-parse", "HEAD"), bool(git(head, "status", "--porcelain"))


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
    data = build_report(setup, results, head, args.base, head_sha, dirty, args.runs,
                        args.only is None)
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
