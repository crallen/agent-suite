#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Check the PR body for a full report covering all affected harnesses.

    PR_BASE="$base_sha" PR_HEAD="$head_sha" PR_BODY="$body" python3 scripts/check-eval-report.py
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from eval_selection import affected_harnesses

MARKER = re.compile(r"^<!-- evals: (.*) -->[ \t]*\r?$", re.MULTILINE)
# An em dash per the spec; an en dash or ASCII hyphens are accepted too,
# since that is what a keyboard produces. [ \t] rather than \s, so the reason
# must be on the opt-out's own line.
OPT_OUT = re.compile(r"^[ \t]*evals: n/a[ \t]*(?:—|–|--|-(?!-))[ \t]*\S", re.MULTILINE)
SHA = re.compile(r"[0-9a-f]{40}")


def covers(data: object, required: set[str]) -> bool:
    if not isinstance(data, dict):
        return False
    models = data.get("harnesses")
    return (
        type(data.get("version")) is int and data["version"] == 2
        and all(isinstance(data.get(k), str) and SHA.fullmatch(data[k]) for k in ("base", "head"))
        and isinstance(data.get("dirty"), bool)
        and type(data.get("runs")) is int and data["runs"] > 0
        and data.get("full") is True
        and isinstance(models, dict) and required <= models.keys() <= {"claude", "codex"}
        and all(isinstance(model, str) and model.strip() for model in models.values())
    )


def has_report(body: str, required: set[str]) -> bool:
    if OPT_OUT.search(body):
        return True
    for match in MARKER.finditer(body):
        try:
            data = json.loads(match[1])
        except (ValueError, RecursionError):
            continue
        if covers(data, required):
            return True
    return False


def main() -> int:
    base = os.environ.get("PR_BASE", "")
    head = os.environ.get("PR_HEAD", "")
    if not SHA.fullmatch(base) or not SHA.fullmatch(head):
        print("eval report: PR_BASE and PR_HEAD must be full commit IDs", file=sys.stderr)
        return 1
    try:
        common = subprocess.check_output(["git", "merge-base", base, head], text=True).strip()
        required = set(affected_harnesses(Path.cwd(), common, head))
    except subprocess.CalledProcessError:
        print("eval report: cannot determine PR changes", file=sys.stderr)
        return 1
    if not required:
        print("eval report: no affected harnesses")
        return 0
    if has_report(os.environ.get("PR_BODY", ""), required):
        print("eval report: found report or exemption")
        return 0
    print(
        f"eval report: missing full coverage for {', '.join(sorted(required))}. "
        "Include the report from `scripts/run-evals.py --base main` without `--only` "
        "or a line `evals: n/a — <reason>` when the change cannot affect behavior.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
