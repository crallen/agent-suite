"""Orchestration: preflight and plans, base and head coordination, individual
runs and confirmation scheduling. Builds the report context for reporting;
never parses arguments or writes outputs, which belong to run-evals.py."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path

from eval_assertions import judge
from eval_cases import load_cases, select
from eval_claude import ClaudeHarness, load_env, resolve_auth
from eval_codex import CodexHarness
from eval_execution import Interrupted, raise_if_stopping, run_concurrently, run_process
from eval_fixtures import prepare_fixture
from eval_harness import BehaviorCase, Case, Harness, Options, UnsupportedAssertion, Verdict
from eval_reporting import HarnessContext, Report, ReportContext
from eval_results import HARNESSES, ROUTING_TIMEOUT, Outcome, RunEvidence, SetupError, redact
from eval_sandbox import check_sandbox
from eval_scoring import CONFIRM_RUNS, CONFIRM_STATUSES, Results, rows_of
from eval_selection import affected_harnesses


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


# --- Entry point for the CLI ------------------------------------------------


def head_revision(head: Path) -> tuple[str, bool]:
    """HEAD's sha, and whether the working tree differs from it (untracked
    files included: a new command file is loaded without being committed)."""
    return git(head, "rev-parse", "HEAD"), bool(git(head, "status", "--porcelain"))


def execute(head: Path, setup: Setup, base_ref: str, runs: int, jobs: int,
            full: bool) -> Report:
    """Run every plan on both sides, confirm flagged cases and build the report."""
    head_sha, dirty = head_revision(head)
    print(f"run-evals: {', '.join(setup.plans)}, {runs} runs x 2 sides, {jobs} jobs; "
          f"base {base_ref} ({setup.base_sha[:12]})", file=sys.stderr)
    with eval_sides(head, setup) as sides:
        results = evaluate(setup.plans, sides, runs, jobs)
    return build_report(setup, results, head, base_ref, head_sha, dirty, runs, full)
