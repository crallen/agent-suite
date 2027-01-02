"""Scoring: pass rates, statuses, Fisher's exact test, confirmation decisions
and the exit policy. Consumes verdicts; never touches files, credentials or
processes."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from math import comb

from eval_harness import Case, Verdict
from eval_results import Outcome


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


def rows_of(cases: Sequence[Case], outcomes: Sequence[Outcome]) -> list[Row]:
    def rate(case_id: str, side: str) -> Rate:
        return Rate.of(o.verdict for o in outcomes if o.case_id == case_id and o.side == side)
    missing = {o.case_id: o.verdict.detail for o in outcomes if o.verdict.unsupported}
    return [Row(c.id, rate(c.id, "base"), rate(c.id, "head"), unsupported=missing.get(c.id))
            for c in cases]


Results = dict[str, tuple[list[Row], list[Outcome]]]
