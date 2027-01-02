"""Reporting: the Markdown report with its version 2 marker, the findings JSON,
head comparisons and confirmation presentation.

Consumes scored results through a runner-built ReportContext and never changes
them. Never imports the runner, reads credentials or runs Git: the context
carries what a report needs, with auth values reachable only through its
redaction function.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from eval_harness import Case, RoutingCase
from eval_results import HARNESSES, Outcome, SetupError
from eval_scoring import CONFIRM_RUNS, Results, Row, gap_p_value

REPORT_VERSION = 2
NOTABLE = ("REGRESSION", "FIXED", "UNSTABLE", "INCONCLUSIVE")
STATUSES = (*NOTABLE, "PASS", "FAIL")
TIERS = (("routing/", "Routing"), ("behavior/", "Behavior"))


@dataclass(frozen=True)
class HarnessContext:
    """What a report says about one harness's plan: its runnable cases, the
    cases it cannot or will not run, and its configured model, effort and CLI
    version ("" when unset)."""

    cases: Sequence[Case]
    unsupported: Mapping[str, str]
    excluded: Mapping[str, str]
    model: str = ""
    effort: str = ""
    version: str = ""


@dataclass(frozen=True)
class ReportContext:
    """Everything besides the results a report needs. `redact` is bound to
    every selected plan's auth values, which appear nowhere else here."""

    base_ref: str
    base_sha: str
    head_sha: str
    dirty: bool
    runs: int
    full: bool
    harnesses: Mapping[str, HarnessContext]
    suite_root: Path
    routing_timeout: int
    redact: Callable[[str], str] = field(repr=False, compare=False)


@dataclass(frozen=True)
class Report:
    context: ReportContext
    results: Results

    def clean(self, text: str) -> str:
        return self.context.redact(text)

    def metadata(self, name: str) -> dict:
        harness = self.context.harnesses[name]
        _, outcomes = self.results[name]
        models = {o.model for o in outcomes if o.model}
        if len(models) > 1:
            raise SetupError(f"{name}: inconsistent models across runs")
        return {
            "model": next(iter(models), harness.model or "default"),
            "effort": harness.effort or "default",
            "version": harness.version or "unavailable",
            "plugins": sorted({p for o in outcomes for p in o.plugins}),
            "warnings": sorted({w for o in outcomes if o.result for w in o.result.isolation_warnings}),
        }

    def marker(self) -> dict:
        ctx = self.context
        return {
            "version": REPORT_VERSION, "base": ctx.base_sha, "head": ctx.head_sha,
            "dirty": ctx.dirty, "runs": ctx.runs,
            "full": ctx.full and all(r.unsupported is None
                                     for rows, _ in self.results.values() for r in rows),
            "harnesses": {name: self.clean(self.metadata(name)["model"]) for name in self.results},
        }


def comparisons(results: Results, harnesses: Mapping[str, HarnessContext]) -> dict[str, str]:
    """Shared IDs have equivalent intent by the validated coverage inventory."""
    if len(results) < 2:
        return {}
    claude, codex = ({r.case_id: r for r in results[name][0]} for name in HARNESSES)
    ids = set(claude) | set(codex)
    for harness in harnesses.values():
        ids.update(harness.unsupported)
        ids.update(harness.excluded)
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


def render_report(report: Report) -> str:
    ctx = report.context
    head = ctx.head_sha[:12] + ("-dirty" if ctx.dirty else "")
    marker = report.marker()
    scope = "full" if marker["full"] else "partial"
    lines = ["## Eval report", "",
             f"Base `{ctx.base_ref}` (`{ctx.base_sha[:12]}`) vs head `{head}`, "
             f"{ctx.runs} runs per case per side, {scope} selection."]
    tables = []
    for name, (rows, outcomes) in report.results.items():
        harness = ctx.harnesses[name]
        meta = report.metadata(name)
        missing = {**harness.unsupported, **{r.case_id: r.unsupported for r in rows
                                            if r.unsupported is not None}}
        counts = {s: sum(r.status == s for r in rows) for s in STATUSES}
        counts.update({"UNSUPPORTED": len(missing), "N/A": len(harness.excluded)})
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
            category = " (rate limit)" if "rate limit" in errors[0].verdict.detail.lower() else ""
            lines.append(f"- {len(errors)} infrastructure {noun}. First example "
                         f"`{errors[0].case_id}` {errors[0].side}{category}")
        if meta["plugins"]:
            lines.append(f"> Isolation warning: init listed plugins ({', '.join(meta['plugins'])})")
        for warning in meta["warnings"][:5]:
            lines.append(f"> Isolation warning: {warning[:200]}")
        if len(meta["warnings"]) > 5:
            lines.append(f"> {len(meta['warnings']) - 5} more isolation warnings omitted.")
        gaps = (("UNSUPPORTED", missing), ("N/A", harness.excluded))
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
    labels = comparisons(report.results, ctx.harnesses)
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
    ctx = report.context
    data = {
        "version": REPORT_VERSION, "base": {"ref": ctx.base_ref, "sha": ctx.base_sha},
        "head": {"sha": ctx.head_sha, "dirty": ctx.dirty},
        "runs": ctx.runs, "full": report.marker()["full"], "harnesses": {},
    }
    if len(report.results) > 1:
        data["comparisons"] = comparisons(report.results, ctx.harnesses)
    for name, (rows, outcomes) in report.results.items():
        harness = ctx.harnesses[name]
        meta = report.metadata(name)
        data["harnesses"][name] = {
            **meta, "excluded": harness.excluded, "unsupported": harness.unsupported,
            "cases": _case_findings(ctx, harness.cases, rows, outcomes),
        }
        if name == "claude":
            data.update(model=meta["model"], plugins=meta["plugins"],
                        cases=_case_findings(ctx, harness.cases, rows, outcomes, legacy=True))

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


def _case_findings(ctx: ReportContext, cases: Sequence[Case], rows: Sequence[Row],
                   outcomes: Sequence[Outcome], *, legacy: bool = False) -> list[dict]:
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
                fixture=os.path.relpath(case.fixture, ctx.suite_root) if case.fixture else None,
                timeout=ctx.routing_timeout if routing else case.timeout,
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
                              "unopened": sorted(result.capabilities.unopened),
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
