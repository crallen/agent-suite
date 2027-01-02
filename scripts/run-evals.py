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
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from eval_claude import (
    ROUTE_WINDOW, ClaudeParser, assertion_env, build_config, child_env, classify,
    claude_command, load_env, read_stream, resolve_auth,
)
from eval_execution import install_stop_handlers
from eval_reporting import findings_of, render_report
from eval_results import HARNESSES, SetupError
from eval_runner import Setup, execute, git, preflight
from eval_scoring import CONFIRM_RUNS, exit_code


# --- Dry run ----------------------------------------------------------------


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


# --- Entry point ------------------------------------------------------------


def suite_root() -> Path:
    return Path(git(Path(__file__).resolve().parent, "rev-parse", "--show-toplevel"))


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
        return write_outputs(args, head, setup)
    except (SetupError, ValueError, OSError, subprocess.SubprocessError, ImportError) as err:
        print(f"run-evals: {err}", file=sys.stderr)
        return 2


def write_outputs(args: argparse.Namespace, head: Path, setup: Setup) -> int:
    report = execute(head, setup, args.base, args.runs, args.jobs, args.only is None)
    markdown = render_report(report)
    if args.out:
        write_output(Path(args.out), markdown)
        print(f"run-evals: report written to {args.out}", file=sys.stderr)
    else:
        sys.stdout.write(markdown)
    if args.findings:
        findings = findings_of(report)
        write_output(Path(args.findings), json.dumps(findings, indent=2))
        print(f"run-evals: findings written to {args.findings}", file=sys.stderr)
    return exit_code(r.status for rows, _ in report.results.values() for r in rows)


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
