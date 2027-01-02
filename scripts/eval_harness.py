"""Shared execution contract for eval adapters and the runner."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import ContextManager, Literal, Mapping, Protocol

Permission = Literal["read-only", "workspace-write", "git-write"]
ActionKind = Literal["skill_load", "agent_start", "file_read", "file_edit", "shell", "final_response"]

# The tool that spawns a subagent: `Task` in the init event's tool list,
# `Agent` in tool_use blocks. Native-tool matchers treat the two as one.
AGENT_TOOLS = frozenset({"Agent", "Task"})


@dataclass(frozen=True)
class Verdict:
    passed: bool
    counted: bool
    detail: str
    unsupported: bool = False


class UnsupportedAssertion(Exception):
    """Catch at the assertion boundary, separately from execution errors."""

    def verdict(self) -> Verdict:
        return Verdict(False, False, str(self), unsupported=True)


@dataclass(frozen=True)
class Capabilities:
    """Evidence the adapter can reliably observe, independent of what occurred."""

    actions: frozenset[ActionKind] = frozenset()
    complete_routing: bool = False
    native_tools: bool = False
    permissions: frozenset[Permission] = frozenset()

    # First sequence where the adapter could have missed an action of this kind.
    gaps: Mapping[ActionKind, int] = field(default_factory=dict)
    unopened: frozenset[str] = frozenset()  # Skill matchers with no open during the turn.

    def require(self, *kinds: ActionKind, through: int | None = None) -> None:
        missing = set(kinds) - self.actions
        if through is not None:
            missing = {k for k in missing if self.gaps.get(k, 0) <= through}
        if missing:
            raise UnsupportedAssertion("Cannot observe " + ", ".join(sorted(missing)))

    def require_negative_routing(self) -> None:
        if not self.complete_routing:
            raise UnsupportedAssertion("Incomplete visibility into the routing window")


@dataclass(frozen=True)
class Action:
    """Subject is a normalized path, identifier, command, or response text.
    Actions from one atomic operation share a sequence number.
    """

    kind: ActionKind
    subject: str
    sequence: int
    native_type: str
    arguments: dict = field(default_factory=dict)
    parent_tool_use_id: str | None = None

    def precedes(self, other: Action) -> bool:
        if self.sequence == other.sequence:
            raise UnsupportedAssertion("Cannot order actions within one atomic operation")
        return self.sequence < other.sequence


@dataclass(frozen=True)
class ToolCall:
    name: str
    input: dict
    parent_tool_use_id: str | None


@dataclass(frozen=True)
class RunResult:
    """Native evidence stays available for legacy assertions and findings."""

    tool_calls: tuple[ToolCall, ...]
    routes: tuple[str, ...]
    final_text: str
    stop: str
    exit_status: int | None
    error_class: Literal["none", "timeout", "error"]
    plugins: tuple[str, ...]
    model: str
    actions: tuple[Action, ...] = ()
    capabilities: Capabilities = Capabilities()
    system_skills: tuple[str, ...] = ()
    isolation_warnings: tuple[str, ...] = ()

    def execution_verdict(self) -> Verdict | None:
        """Check before evaluating assertions. None means the run can be judged."""
        if self.error_class == "error":
            return Verdict(False, False, f"error: {self.final_text[:120]!r}")
        if self.error_class == "timeout":
            return Verdict(False, True, "timeout")
        return None


@dataclass(frozen=True)
class Options:
    """Settings for one selected harness. Only auth for that harness belongs here."""

    model: str | None = None
    effort: str | None = None
    auth: Mapping[str, str] = field(default_factory=dict, repr=False)


@dataclass(frozen=True)
class Invocation:
    argv: tuple[str, ...]
    env: Mapping[str, str] = field(repr=False)


@dataclass(frozen=True)
class Configuration:
    """Paths for one revision. Give each invocation its own writable home."""

    root: Path
    config: Path
    home: Path


@dataclass(frozen=True)
class RoutingCase:
    """Empty targets means the case expects no route."""

    id: str
    prompt: str
    targets: frozenset[str]
    fixture: Path | None = None
    permissions: Permission = "read-only"


@dataclass(frozen=True)
class BehaviorCase:
    id: str
    prompt: str
    allowed_tools: tuple[str, ...] | None  # None inherits the profile defaults
    timeout: float
    stage: bool
    asserts: tuple[dict, ...]
    fixture: Path | None
    permissions: Permission = "read-only"


Case = RoutingCase | BehaviorCase


class EventParser(Protocol):
    def feed(self, line: str) -> bool:
        """Consume one JSONL line. Return True to stop a routing run early."""
        ...

    def finish(self, exit_status: int | None, timed_out: bool) -> RunResult:
        """Finalize with process status, or None for a recording."""
        ...


class Harness(Protocol):
    version: str
    name: str
    capabilities: Capabilities

    def preflight(self, options: Options) -> None:
        """Check CLI availability, credentials, and supported options."""
        ...

    def prepare(self, root: Path) -> ContextManager[Configuration]:
        """Build an isolated configuration from one suite revision."""
        ...

    def command(self, case: Case, config: Configuration, options: Options) -> Invocation:
        """Return the command and isolated execution environment."""
        ...

    def parser(self, case: Case, *, config: Configuration | None = None,
               fixture: Path | None = None) -> EventParser:
        """Create an incremental parser for one run."""
        ...
