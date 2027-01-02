"""Shared run results: outcomes, capped evidence, redaction and setup errors.

Depends only on the harness contract and the standard library, so assertions,
scoring, reporting and the runner can all use it without importing each other.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import islice

from eval_harness import RunResult, ToolCall, Verdict

HARNESSES = ("claude", "codex")
# Seconds. A negative case answers without tools, so it runs to the result.
ROUTING_TIMEOUT = 180
DEFAULT_BEHAVIOR_TIMEOUT = 300
SHELL_ASSERT_TIMEOUT = 60

EVIDENCE_CALLS = 40
SUBJECT_CHARS = 200  # a Write's subject is its whole input
TEXT_CHARS = 2000


class SetupError(Exception):
    """A preflight check failed; the message says how to fix it."""


def _call_subject(call: ToolCall) -> str:
    """What a `<tool>:<regex>` regex runs against: a Bash call's command,
    otherwise the call's whole input as JSON."""
    if call.name == "Bash":
        return str(call.input.get("command", ""))
    return json.dumps(call.input, sort_keys=True)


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
