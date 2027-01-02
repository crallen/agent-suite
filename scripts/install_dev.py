"""Per-harness development overrides: point one harness at a working checkout, and back.

    checkout = inspect_checkout(Path.cwd())          # validate; read-only Git only
    with install_transaction.session(paths, writer) as tx:
        enable(tx, "codex", checkout.root)           # active/codex -> the checkout, membership reconciled
        reconcile(tx, "codex")                        # after edits that change membership
        disable(tx, "codex")                          # back to the latest stable version
    diagnose(paths, manifest)                         # read-only: mode, revision, dirty state, health

A development override changes one harness's activation, `active/<harness>`,
from `current` to the checkout, and records the checkout as that harness's
source. Links keep their activation path, so edits to linked skills show up
at once and only membership changes need `reconcile`. Enabling and disabling
plan only the named harness: other harnesses keep their sources and the pin
is never touched. A stable activation plans only stable harnesses, so an
override survives upgrades and rollbacks; nothing here ever falls back to
stable on its own.

The checkout must be a recognized suite checkout: a Git work tree holding
`skills/`, `platforms/claude/` and `scripts/validate-config.py`, the rule the
suite-maintenance workflows use. It is inspected with read-only Git commands
run without optional locks, so the installer never resets, cleans, switches
branches in, or writes to it, not even an index refresh.

A checkout whose Git directory lives inside another repository's
`.git/modules` (a submodule of dotfiles, or a worktree of one) works, but it
depends on that parent repository; enabling it returns a `NestedGitDir`
warning with the resolved Git directory and how to relocate.

Standard library only, Python 3.12+.
"""

from __future__ import annotations

import dataclasses
import datetime
import os
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import install_bootstrap as ib
import install_cli
import install_git
import install_plan as ip
import install_transaction as it
from install_state import HARNESSES, HarnessRecord, Manifest, Paths

REQUIRED = ("skills", "platforms/claude", "scripts/validate-config.py")
CLONE_URL = "https://github.com/crallen/agent-suite.git"

# Health of one harness, as `diagnose` reports it.
HEALTHY = "healthy"
DRIFT = "drift"                      # new, removed or repairable links, or a stale activation
CONFLICT = "conflict"                # the plan is blocked by an ownership conflict
BROKEN_OVERRIDE = "broken-override"  # the development checkout is missing or invalid
UNINSTALLED = "uninstalled"


class DevError(ib.BootstrapError):
    """A development override cannot be changed as asked; nothing was written."""


class InvalidCheckout(DevError):
    """The source is not a usable suite checkout."""

    def __init__(self, source: Path | str, reason: str) -> None:
        self.source = str(source)
        self.reason = reason
        super().__init__(f"{source} is not a usable agent-suite checkout: {reason}", install_cli.EXIT_USAGE)


class BrokenOverride(DevError):
    """A harness in development whose checkout is missing or invalid; return to stable is offered."""

    def __init__(self, harness: str, source: str, reason: str, stable: bool = True) -> None:
        self.harness = harness
        self.source = source
        self.problem = f"development checkout {source} {reason}"
        super().__init__(f"{harness} is in development on {source}, which {reason}. "
                         f"{return_to_stable(harness, stable)}", install_cli.EXIT_DRIFT)


class OverrideBlocked(DevError):
    """The plan has conflicts; nothing was written."""

    def __init__(self, plan: ip.Plan) -> None:
        self.plan = plan
        detail = "; ".join(f"{c.harness} {c.path or '-'}: {c.detail}" for c in plan.conflicts)
        super().__init__(f"blocked by {len(plan.conflicts)} conflicts: {detail}", install_cli.EXIT_DRIFT)


class NotInstalled(DevError):
    def __init__(self, harness: str) -> None:
        super().__init__(f"{harness} is not installed", install_cli.EXIT_DRIFT)


def return_to_stable(harness: str, stable: bool = True) -> str:
    """The way back for a harness whose override is broken; without a stable version, removal."""
    if not stable:
        return (f"No stable version is installed to return it to: restore the checkout and run "
                f"`agent-suite repair --harness {harness}`, or run `agent-suite uninstall --harness {harness}` "
                "to remove it.")
    return (f"Run `agent-suite dev disable {harness}` to return it to the stable version, or restore "
            f"the checkout and run `agent-suite repair --harness {harness}`.")


class NoStableVersion(DevError):
    """A development harness cannot return to stable because no stable version is installed."""

    def __init__(self, harness: str) -> None:
        super().__init__(f"{harness} cannot return to a stable version because none is installed. "
                         f"{return_to_stable(harness, stable=False)}", install_cli.EXIT_DRIFT)


# ---------------------------------------------------------------- checkouts


@dataclasses.dataclass(frozen=True)
class NestedGitDir:
    """A checkout whose Git data is stored inside a parent repository."""

    git_dir: Path
    parent: Path  # the parent repository's work tree

    @property
    def guidance(self) -> str:
        return (f"The checkout's Git directory is {self.git_dir}, inside the repository at {self.parent}. "
                f"Removing or restructuring that repository, such as retiring its agent-suite submodule, "
                f"breaks this checkout and the override with it. Clone the suite on its own "
                f"(git clone {CLONE_URL} ~/projects/agent-suite) and enable the override from that clone.")

    def to_json(self) -> dict[str, str]:
        return {"git_dir": str(self.git_dir), "parent": str(self.parent), "guidance": self.guidance}


@dataclasses.dataclass(frozen=True)
class Checkout:
    """A validated suite checkout as Git reports it, read without writing."""

    root: Path               # the canonical work tree root
    git_dir: Path            # the resolved Git directory
    revision: str | None     # HEAD's commit, None before the first commit
    branch: str | None       # None when HEAD is detached
    changes: int | None      # paths with uncommitted changes, untracked included; None when not inspected
    nested: NestedGitDir | None

    @property
    def dirty(self) -> bool | None:
        """Whether it has uncommitted changes; None when its configuration would run a program to tell."""
        return None if self.changes is None else self.changes > 0

    def to_json(self) -> dict[str, Any]:
        return {"root": str(self.root), "git_dir": str(self.git_dir), "revision": self.revision,
                "branch": self.branch, "dirty": self.dirty, "changes": self.changes,
                "nested_git_dir": self.nested.to_json() if self.nested else None}


def inspect_checkout(source: Path | str) -> Checkout:
    """Validate `source` as a suite checkout and describe it. Raises InvalidCheckout.

    `source` may be the work tree root or a directory inside it, as a
    working directory is; the root is what gets recorded.
    """
    source = Path(source)
    if not source.is_absolute():
        raise InvalidCheckout(source, "the source must be an absolute path")
    if not source.is_dir():
        raise InvalidCheckout(source, "it does not exist or is not a directory")
    found = _git(source, "rev-parse", "--show-toplevel", "--absolute-git-dir")
    lines = found.stdout.decode(errors="replace").splitlines()
    if found.returncode != 0 or len(lines) != 2:
        raise InvalidCheckout(source, "it is not inside a Git work tree")
    root, git_dir = Path(os.path.realpath(lines[0])), Path(os.path.realpath(lines[1]))
    missing = [name for name in REQUIRED if not os.path.lexists(root / name)]
    if missing:
        raise InvalidCheckout(root, f"it lacks {', '.join(missing)}, so it is not the suite")

    head = _git(root, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    revision = head.stdout.decode().strip() if head.returncode == 0 else None
    branch = _git(root, "symbolic-ref", "--quiet", "--short", "HEAD")
    changes = None  # a clean filter or an include would run with status, so such a checkout is not asked
    if not install_git.unsafe_config(git_dir):
        status = _git(root, "status", "--porcelain=v1", "--untracked-files=normal", "--ignore-submodules=all")
        if status.returncode != 0:
            raise InvalidCheckout(root, f"git status failed: {_detail(status)}")
        changes = len(status.stdout.splitlines())  # one line per path; names with newlines are quoted
    return Checkout(root, git_dir, revision or None,
                    branch.stdout.decode().strip() if branch.returncode == 0 else None,
                    changes, nested_git_dir(root, git_dir))


def nested_git_dir(root: Path, git_dir: Path) -> NestedGitDir | None:
    """The parent repository holding `git_dir` in its `.git/modules`, if any.

    A standalone clone keeps `<root>/.git`; a worktree of one keeps
    `<clone>/.git/worktrees/<name>`. A submodule, or a worktree of one,
    keeps its data under the superproject's `.git/modules/`, which is what
    the warning is about.
    """
    for ancestor in git_dir.parents:
        if ancestor.name == ".git":
            inside = git_dir.relative_to(ancestor).parts
            if inside and inside[0] == "modules":
                return NestedGitDir(git_dir, ancestor.parent)
            return None
    return None


# ---------------------------------------------------------------- transitions


@dataclasses.dataclass(frozen=True)
class Change:
    """A committed override change, or a no-op when `plan` is None."""

    harness: str
    plan: ip.Plan | None
    manifest: Manifest
    checkout: Checkout | None = None

    @property
    def warning(self) -> NestedGitDir | None:
        return self.checkout.nested if self.checkout else None


def plan_enable(paths: Paths, manifest: Manifest, harness: str, checkout: Checkout) -> ip.Plan:
    """Plan putting `harness` on `checkout`; touches only that harness. Never mutates."""
    _require_harness(harness)
    record = HarnessRecord("development", str(checkout.root))
    return ip.plan(paths, manifest, ip.Request(install=(harness,), modes={harness: record}))


def plan_disable(paths: Paths, manifest: Manifest, harness: str) -> ip.Plan:
    """Plan returning `harness` to the stable version's membership. Never mutates."""
    _require_harness(harness)
    return ip.plan(paths, manifest, ip.Request(install=(harness,), modes={harness: HarnessRecord("stable")}))


def enable(tx: it.Session, harness: str, source: Path | str, *, verifiers: Sequence[it.Verifier] = (),
           now: datetime.datetime | None = None) -> Change:
    """Point `harness` at the checkout at `source` and reconcile its membership.

    An uninstalled harness is installed directly in development. Enabling a
    different checkout replaces the override, since that is what was asked.
    The pin and every other harness are left alone.
    """
    checkout = inspect_checkout(source)
    plan = plan_enable(tx.paths, tx.manifest, harness, checkout)
    return Change(harness, _apply(tx, plan, verifiers, now), tx.manifest, checkout)


def reconcile(tx: it.Session, harness: str, *, verifiers: Sequence[it.Verifier] = (),
              now: datetime.datetime | None = None) -> Change:
    """Reconcile a development harness with its checkout's current membership.

    A missing or invalid checkout raises BrokenOverride, offering the return
    to stable, and never falls back by itself.
    """
    record = _record(tx.manifest, harness)
    if record.mode != "development":
        raise DevError(f"{harness} is not in development; repair reconciles stable harnesses",
                       install_cli.EXIT_DRIFT)
    checkout = _override_checkout(harness, record, tx.manifest.current is not None)
    plan = ip.plan(tx.paths, tx.manifest, ip.Request(install=(harness,)))
    return Change(harness, _apply(tx, plan, verifiers, now), tx.manifest, checkout)


def disable(tx: it.Session, harness: str, *, verifiers: Sequence[it.Verifier] = (),
            now: datetime.datetime | None = None) -> Change:
    """Return `harness` to the stable version: restore stable membership and remove dev-only links.

    Works with the checkout gone, since removal checks only the links the
    suite recorded. A harness already stable is a no-op.
    """
    record = _record(tx.manifest, harness)
    if record.mode != "development":
        return Change(harness, None, tx.manifest)
    if tx.manifest.current is None:
        raise NoStableVersion(harness)
    plan = plan_disable(tx.paths, tx.manifest, harness)
    return Change(harness, _apply(tx, plan, verifiers, now), tx.manifest)


def _apply(tx: it.Session, plan: ip.Plan, verifiers: Sequence[it.Verifier],
           now: datetime.datetime | None) -> ip.Plan:
    if plan.blocked:
        raise OverrideBlocked(plan)
    if plan.changes_current:  # never expected: overrides must not move the stable version
        raise AssertionError("a development override plan must not change current")
    tx.apply(plan, verifiers=verifiers, now=now)
    return plan


def _record(manifest: Manifest, harness: str) -> HarnessRecord:
    _require_harness(harness)
    record = manifest.harnesses.get(harness)
    if record is None:
        raise NotInstalled(harness)
    return record


def _override_checkout(harness: str, record: HarnessRecord, stable: bool = True) -> Checkout:
    assert record.source is not None
    try:
        checkout = inspect_checkout(record.source)
    except InvalidCheckout as error:
        raise BrokenOverride(harness, record.source, f"is no longer usable: {error.reason}", stable) from None
    if str(checkout.root) != record.source:
        raise BrokenOverride(harness, record.source, f"now resolves to another checkout root, {checkout.root}",
                             stable)
    return checkout


def _require_harness(harness: str) -> None:
    if harness not in HARNESSES:
        raise DevError(f"unknown harness {harness!r}; expected one of {', '.join(HARNESSES)}",
                       install_cli.EXIT_USAGE)


# ---------------------------------------------------------------- diagnostics


@dataclasses.dataclass(frozen=True)
class Diagnosis:
    """One harness's override state. `revision` is the stable version or the checkout's HEAD."""

    harness: str
    mode: str  # "uninstalled", "stable" or "development"
    source: str | None
    revision: str | None
    health: str
    problems: tuple[str, ...] = ()
    checkout: Checkout | None = None
    remedy: str | None = None

    @property
    def healthy(self) -> bool | None:
        return None if self.mode == UNINSTALLED else self.health == HEALTHY

    def to_json(self) -> dict[str, Any]:
        return {
            "harness": self.harness, "mode": self.mode, "source": self.source, "revision": self.revision,
            "health": self.health, "healthy": self.healthy, "problems": list(self.problems),
            "branch": self.checkout.branch if self.checkout else None,
            "dirty": self.checkout.dirty if self.checkout else None,
            "changes": self.checkout.changes if self.checkout else None,
            "nested_git_dir": self.checkout.nested.to_json() if self.checkout and self.checkout.nested else None,
            "remedy": self.remedy,
        }


def diagnose(paths: Paths, manifest: Manifest, harnesses: Sequence[str] = HARNESSES) -> tuple[Diagnosis, ...]:
    """Each harness's mode, resolved revision, checkout state and health. Reads only; no lock, no network."""
    found = []
    for harness in harnesses:
        _require_harness(harness)
        record = manifest.harnesses.get(harness)
        if record is None:
            found.append(Diagnosis(harness, UNINSTALLED, None, None, UNINSTALLED))
        elif record.mode == "stable":
            found.append(_planned(paths, manifest, harness, record, manifest.current, None))
        else:
            try:
                checkout = _override_checkout(harness, record, manifest.current is not None)
            except BrokenOverride as error:
                found.append(Diagnosis(harness, record.mode, record.source, None, BROKEN_OVERRIDE,
                                       (error.problem,),
                                       remedy=return_to_stable(harness, manifest.current is not None)))
                continue
            found.append(_planned(paths, manifest, harness, record, checkout.revision, checkout))
    return tuple(found)


def _planned(paths: Paths, manifest: Manifest, harness: str, record: HarnessRecord,
             revision: str | None, checkout: Checkout | None) -> Diagnosis:
    plan = ip.plan(paths, manifest, ip.Request(install=(harness,)))
    conflicts = [f"{c.kind}: {c.path or '-'}: {c.detail}" for c in plan.conflicts]
    changes = [f"{a.kind}: {a.path}" + (f" ({a.reason})" if a.reason else "") for a in plan.changes]
    health = CONFLICT if conflicts else DRIFT if changes else HEALTHY
    remedy = None
    if health == DRIFT:
        remedy = f"Run `agent-suite repair --harness {harness}` to reconcile its links."
    return Diagnosis(harness, record.mode, record.source, revision, health, (*conflicts, *changes),
                     checkout, remedy)


# ---------------------------------------------------------------- Git


def _git(work_tree: Path, *args: str) -> subprocess.CompletedProcess:
    """Run a local, read-only Git command in `work_tree` under the installer's Git policy."""
    return install_git.run(args, work_tree=work_tree)


def _detail(result: subprocess.CompletedProcess) -> str:
    return result.stderr.decode(errors="replace").strip() or f"exit {result.returncode}"
