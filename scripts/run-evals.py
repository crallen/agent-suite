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
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path

from eval_harness import BehaviorCase, Case, UnsupportedAssertion, Verdict

from eval_claude import (
    ROUTE_WINDOW, ClaudeHarness, ClaudeParser, assertion_env, build_config, child_env,
    classify, claude_command, load_env, read_stream, resolve_auth,
)
from eval_harness import Harness, Options
from eval_codex import CodexHarness
from eval_sandbox import check_sandbox
from eval_selection import affected_harnesses
from eval_results import (
    HARNESSES, ROUTING_TIMEOUT, Outcome, RunEvidence, SetupError,
    redact,
)
from eval_scoring import CONFIRM_RUNS, CONFIRM_STATUSES, Results, exit_code, rows_of
from eval_reporting import HarnessContext, Report, ReportContext, findings_of, render_report
from eval_assertions import judge
from eval_cases import load_cases, select
from eval_fixtures import prepare_fixture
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
