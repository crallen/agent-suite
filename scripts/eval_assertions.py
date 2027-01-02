"""Assertion schema checks, action and native tool matchers, shell assertions
and verdicts: they consume a run's evidence and never start a harness.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import get_args

import prose_score  # scripts/, beside this file, which Python puts on sys.path
from eval_claude import AGENT_TOOLS
from eval_execution import live_process
from eval_harness import (
    Action, ActionKind, Capabilities, Case, RoutingCase, RunResult, ToolCall,
    UnsupportedAssertion, Verdict,
)
from eval_results import SHELL_ASSERT_TIMEOUT, _call_subject
from eval_sandbox import shell_assertion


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
            if spec["first"] not in _capabilities(result).unopened:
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
    invocation = shell_assertion(command)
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
    `shell` and a `prose` shell source run with read-only `scratch`; `no_paths`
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
