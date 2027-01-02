#!/usr/bin/env python3
"""The agent-suite installer commands: install, status, check, repair and uninstall.

    install.py install [--harness NAME]... [--dry-run] [--json]
    install.py repair [--harness NAME]... [--dry-run] [--json]
    install.py uninstall --harness NAME [--harness NAME]... [--dry-run] [--json]
    install.py check [--harness NAME]... [--json]
    install.py status [--harness NAME]... [--json]
    install.py recover [--json]

Exit codes: 0 success or healthy, 1 drift, validation failure or conflict,
2 invalid arguments, configuration or missing prerequisite, 3 the operation
failed and the previous state was restored, 4 recovery needs manual
intervention.

Mutating commands hold the operation lock through an
`install_transaction.session`, which recovers an unfinished transaction
first. `--dry-run`, `check` and `status` take no lock, write nothing and
need no network; they report an unfinished transaction instead of
recovering it.

Content comes from a version already materialized under
`$XDG_DATA_HOME/agent-suite/versions/<sha>`. `run()` takes the version to
install and the installer identity writing the journal as arguments;
`install_bootstrap` supplies both when `scripts/install.py` or the launcher
runs an installed version. Called without them, `install` and every real
mutation exit 2.

Claude settings follow one rule: install and repair seed an absent settings
file and verify what they seeded inside the transaction; a pre-existing file
is never changed, and its missing rules are printed as remediation while the
command still succeeds. `check` reports the same gap and exits 1. Output
names paths and the suite's own requirements, never a settings file's
contents.

Standard library only, Python 3.12+.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import json
import os
import stat
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, NoReturn, TextIO

import install_plan as ip
import install_settings
import install_state
import install_transaction as it
from install_harnesses import SettingsRequirements
from install_state import HARNESSES, Manifest, Paths, VersionRecord

EXIT_OK = 0
EXIT_DRIFT = 1
EXIT_USAGE = 2
EXIT_RESTORED = 3
EXIT_MANUAL = 4


@dataclasses.dataclass(frozen=True)
class MaterializedVersion:
    """A version directory already present under the version store, and how it was obtained."""

    sha: str
    provenance: str  # "upstream" or "local"


class _Stop(Exception):
    """End the command with `exit_code` and `message` reported as an error."""

    def __init__(self, exit_code: int, message: str) -> None:
        super().__init__(message)
        self.exit_code = exit_code


@dataclasses.dataclass
class Outcome:
    """Everything a command reports, rendered as text or JSON."""

    command: str
    dry_run: bool = False
    exit_code: int = EXIT_OK
    harnesses: list[str] = dataclasses.field(default_factory=list)
    revision: dict[str, Any] = dataclasses.field(default_factory=dict)
    actions: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    conflicts: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    health: dict[str, dict[str, Any]] = dataclasses.field(default_factory=dict)
    settings: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    pending_recovery: dict[str, Any] | None = None
    messages: list[str] = dataclasses.field(default_factory=list)
    errors: list[str] = dataclasses.field(default_factory=list)

    def fail(self, exit_code: int, message: str) -> None:
        self.exit_code = max(self.exit_code, exit_code)
        self.errors.append(message)

    def record_plan(self, plan: ip.Plan) -> None:
        self.harnesses = list(plan.harnesses)
        self.revision.update({"current_before": plan.current_before, "current_after": plan.current_after})
        self.actions = [a.to_json() for a in plan.changes]
        self.conflicts = [c.to_json() for c in plan.conflicts]

    def to_json(self) -> dict[str, Any]:
        return {
            "command": self.command,
            "dry_run": self.dry_run,
            "exit_code": self.exit_code,
            "ok": self.exit_code == EXIT_OK,
            "harnesses": self.harnesses,
            "revision": self.revision,
            "actions": self.actions,
            "conflicts": self.conflicts,
            "health": self.health,
            "settings": self.settings,
            "pending_recovery": self.pending_recovery,
            "messages": self.messages,
            "errors": self.errors,
        }

    def text(self) -> list[str]:
        lines = []
        for key in ("installer", "expected", "actual", "retained_versions"):
            if key in self.revision:
                lines.append(f"{key.replace('_', ' ')}: {self.revision[key] if self.revision[key] is not None else '-'}")
        if self.pending_recovery is not None:
            pending = self.pending_recovery
            lines.append(f"pending recovery: {pending['journal']} ({pending['phase'] or 'unreadable'}, "
                         f"{len(pending['affected'])} paths)")
        for harness, record in self.health.items():
            state = {True: "healthy", False: "unhealthy", None: ""}[record["healthy"]]
            lines.append(" ".join(filter(None, [f"{harness}:", record["mode"], record.get("revision"), state])))
            lines.extend(f"  {problem}" for problem in record["problems"])
        for action in self.actions:
            reason = f" ({action['reason']})" if action["reason"] else ""
            lines.append(f"{action['kind']} {action['harness']} {action['path']}{reason}")
        for conflict in self.conflicts:
            lines.append(f"conflict {conflict['kind']} {conflict['harness']} {conflict['path'] or '-'}: "
                         f"{conflict['detail']}")
        for report in self.settings:
            if report["seeded"]:
                lines.append(f"seeded {report['path']} from the suite defaults")
            lines.extend(report["remediation"])
        lines.extend(self.messages)
        return lines


# ---------------------------------------------------------------- entry points


def run(argv: Sequence[str], *, environ: Mapping[str, str],
        version: MaterializedVersion | None = None, writer: it.Writer | None = None,
        stdout: TextIO | None = None, stderr: TextIO | None = None) -> int:
    """Run one command and return its exit code.

    `version` is the materialized version `install` activates, and `writer`
    the installer identity that journals a mutation. The bootstrap supplies
    both; without a version, install reuses the recorded `current`, and
    without a writer, nothing can be mutated.
    """
    stdout = stdout or sys.stdout
    stderr = stderr or sys.stderr
    as_json = "--json" in argv
    try:
        args = _parser().parse_args(list(argv))
    except _Stop as stop:
        outcome = Outcome(command=argv[0] if argv else "")
        outcome.fail(stop.exit_code, str(stop))
        return _emit(outcome, as_json, stdout, stderr)
    except SystemExit as exit_:  # --help
        return int(exit_.code or 0)

    outcome = Outcome(command=args.command, dry_run=getattr(args, "dry_run", False))
    try:
        paths = install_state.resolve_paths(environ)
        COMMANDS[args.command](outcome, args, paths, version, writer)
    except _Stop as stop:
        outcome.fail(stop.exit_code, str(stop))
    except install_state.PathConfigError as error:
        outcome.fail(EXIT_USAGE, str(error))
    return _emit(outcome, args.json, stdout, stderr)


def main() -> int:
    return run(sys.argv[1:], environ=os.environ)


def _emit(outcome: Outcome, as_json: bool, stdout: TextIO, stderr: TextIO) -> int:
    if as_json:
        json.dump(outcome.to_json(), stdout, indent=2, sort_keys=True)
        stdout.write("\n")
    else:
        for line in outcome.text():
            print(line, file=stdout)
        for error in outcome.errors:
            print(f"agent-suite: error: {error}", file=stderr)
    return outcome.exit_code


def parse_args(argv: Sequence[str]) -> argparse.Namespace | None:
    """The parsed command line, or None when it is invalid; `run` reports why."""
    try:
        return _parser().parse_args(list(argv))
    except _Stop:
        return None


class _Parser(argparse.ArgumentParser):
    """Exits 2 through `_Stop` on a usage error and accepts no abbreviated option."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)

    def error(self, message: str) -> NoReturn:
        raise _Stop(EXIT_USAGE, f"{message} (see --help)")


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--harness", action="append", choices=HARNESSES, default=[],
                        help="select a harness; repeat for several")
    common.add_argument("--json", action="store_true", help="print machine-readable output")
    mutating = argparse.ArgumentParser(add_help=False, parents=[common])
    mutating.add_argument("--dry-run", action="store_true", help="plan and report without writing anything")

    parser = _Parser(prog="agent-suite", description="Install and verify the agent suite.")
    commands = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)
    commands.add_parser("install", parents=[mutating],
                        help="install selected harnesses (default: the installed ones, or all on a fresh machine)")
    commands.add_parser("repair", parents=[mutating],
                        help="reconcile installed harnesses against their active source")
    commands.add_parser("uninstall", parents=[mutating],
                        help="remove verified suite entries of the selected harnesses")
    commands.add_parser("check", parents=[common], help="verify installed harnesses without repairing")
    commands.add_parser("status", parents=[common], help="report modes, revisions, health and recovery")
    output = argparse.ArgumentParser(add_help=False)
    output.add_argument("--json", action="store_true", help="print machine-readable output")
    commands.add_parser("recover", parents=[output], help="finish an interrupted transaction")
    return parser


# ---------------------------------------------------------------- commands


def _install(outcome: Outcome, args: argparse.Namespace, paths: Paths,
             version: MaterializedVersion | None, writer: it.Writer | None) -> None:
    manifest = _read_manifest(paths)
    new_versions = _new_versions(manifest, version) if version is not None else {}

    def request(manifest: Manifest) -> ip.Request:
        # Without an offered version, reuse `current` as recovery left it.
        revision = version.sha if version is not None else manifest.current
        if revision is None:
            raise _Stop(EXIT_USAGE, "no suite version is installed or offered to install; "
                                    "install from a suite checkout with its bootstrap")
        if not paths.version(revision).is_dir():
            raise _Stop(EXIT_USAGE, f"version {revision} is not materialized at {paths.version(revision)}")
        # An existing installation keeps its harnesses; only a fresh machine gets all of them.
        installed = tuple(h for h in HARNESSES if h in manifest.harnesses)
        return ip.Request(install=tuple(args.harness) or installed or HARNESSES, revision=revision)

    _mutate(outcome, args, paths, writer, request, new_versions=new_versions, seed=True)


def _repair(outcome: Outcome, args: argparse.Namespace, paths: Paths,
            version: MaterializedVersion | None, writer: it.Writer | None) -> None:
    def request(manifest: Manifest) -> ip.Request:
        # Judged against recovered state: an interrupted first install restores to nothing installed.
        installed = [h for h in HARNESSES if h in manifest.harnesses]
        if not installed:
            raise _Stop(EXIT_USAGE, "no harness is installed; run install")
        missing = [h for h in args.harness if h not in manifest.harnesses]
        if missing:
            raise _Stop(EXIT_USAGE, f"not installed: {', '.join(missing)}; run install --harness for it")
        return ip.Request(install=tuple(args.harness) or tuple(installed))

    _read_manifest(paths)
    _mutate(outcome, args, paths, writer, request, new_versions={}, seed=True)


def _uninstall(outcome: Outcome, args: argparse.Namespace, paths: Paths,
               version: MaterializedVersion | None, writer: it.Writer | None) -> None:
    if not args.harness:
        raise _Stop(EXIT_USAGE, "uninstall needs --harness for each harness to remove")
    _read_manifest(paths)
    request = ip.Request(uninstall=tuple(args.harness))
    _mutate(outcome, args, paths, writer, lambda _: request, new_versions={}, seed=False)


def _check(outcome: Outcome, args: argparse.Namespace, paths: Paths,
           version: MaterializedVersion | None, writer: it.Writer | None) -> None:
    manifest = _read_manifest(paths)
    _report_pending(outcome, paths)
    selected = tuple(args.harness) or tuple(h for h in HARNESSES if h in manifest.harnesses)
    if not selected:
        outcome.fail(EXIT_DRIFT, "no harness is installed")
        return
    _report_state(outcome, paths, manifest, selected, writer)
    for harness in selected:
        if outcome.health[harness]["healthy"] is None:
            outcome.fail(EXIT_DRIFT, f"{harness} is not installed")
        elif not outcome.health[harness]["healthy"]:
            outcome.fail(EXIT_DRIFT, f"{harness} is unhealthy")
    if not outcome.errors:
        outcome.messages.append(f"healthy: {', '.join(selected)}")


def _status(outcome: Outcome, args: argparse.Namespace, paths: Paths,
            version: MaterializedVersion | None, writer: it.Writer | None) -> None:
    manifest = _read_manifest(paths)
    _report_pending(outcome, paths)
    _report_state(outcome, paths, manifest, tuple(args.harness) or HARNESSES, writer)


def _recover(outcome: Outcome, args: argparse.Namespace, paths: Paths,
             version: MaterializedVersion | None, writer: it.Writer | None) -> None:
    if writer is None:
        raise _Stop(EXIT_USAGE, "the installer identity is unknown, so no journal can be recovered; "
                                "run the installer through its bootstrap")
    with _storage_errors():
        result = it.recover(paths, writer)
    outcome.messages.append({None: "no unfinished transaction",
                             "committed": "the unfinished transaction had committed; its journal was removed",
                             "restored": "the unfinished transaction was rolled back"}[result])


COMMANDS = {"install": _install, "repair": _repair, "uninstall": _uninstall,
            "check": _check, "status": _status, "recover": _recover}


# ---------------------------------------------------------------- mutation


def _mutate(outcome: Outcome, args: argparse.Namespace, paths: Paths, writer: it.Writer | None,
            request: Callable[[Manifest], ip.Request], *, new_versions: Mapping[str, VersionRecord],
            seed: bool) -> None:
    """Plan and apply `request(manifest)`, with the manifest read after any recovery."""
    if args.dry_run or writer is None:  # no recovery will run, so judge the recorded state
        unrecovered = request(_read_manifest(paths))
        if args.dry_run:
            _dry_run(outcome, paths, unrecovered, seed)
            return
        raise _Stop(EXIT_USAGE, "the installer identity is unknown, so no transaction can be journaled; "
                                "run the installer through its bootstrap")
    with _storage_errors():
        with it.session(paths, writer) as tx:
            _transact(outcome, paths, tx, request(tx.manifest), new_versions, seed)


@contextlib.contextmanager
def _storage_errors() -> Iterator[None]:
    """Map what a locked operation raises outside a transaction to exit codes.

    A transaction restores its own failures (exit 3), so an OSError that
    reaches here came from the lock or storage before anything changed.
    """
    try:
        yield
    except install_state.LockHeldError as error:
        raise _Stop(EXIT_USAGE, str(error)) from None
    except install_state.StateError as error:
        raise _Stop(EXIT_USAGE, _state_help(error)) from None
    except it.RecoveryError as error:
        raise _Stop(EXIT_MANUAL, str(error)) from None
    except OSError as error:
        raise _Stop(EXIT_USAGE, f"installer storage cannot be used: {error}; nothing was changed") from None


def _dry_run(outcome: Outcome, paths: Paths, request: ip.Request, seed: bool) -> None:
    manifest = _read_manifest(paths)
    _report_pending(outcome, paths)
    plan = _plan(paths, manifest, request)
    outcome.record_plan(plan)
    if seed:
        for harness, requirements in sorted(plan.settings.items()):
            report = install_settings.check_settings(requirements)
            entry = _settings_json(harness, report)
            if report.state == install_settings.ABSENT:
                entry["remediation"] = [f"{report.destination}: would be seeded from the suite defaults"]
            outcome.settings.append(entry)
    if plan.blocked:
        outcome.fail(EXIT_DRIFT, f"blocked by {len(plan.conflicts)} conflicts")
    if outcome.pending_recovery is not None:
        outcome.messages.append("the next real run recovers the unfinished transaction before this plan")
    outcome.messages.append(f"dry run: {len(plan.changes)} changes planned; nothing was written")


def _transact(outcome: Outcome, paths: Paths, tx: it.Session, request: ip.Request,
              new_versions: Mapping[str, VersionRecord], seed: bool) -> None:
    first = _plan(paths, tx.manifest, request)
    outcome.record_plan(first)
    if first.blocked:
        outcome.fail(EXIT_DRIFT, f"blocked by {len(first.conflicts)} conflicts; nothing was written")
        return

    # Settings are seeded before the final plan, so a seed that creates
    # ~/.claude does not invalidate a planned directory creation; the
    # transaction then verifies exactly the files it seeded.
    seeds: list[_Seed] = []
    try:
        if seed:
            for harness, requirements in sorted(first.settings.items()):
                _seed(harness, requirements, seeds)
        plan = _plan(paths, tx.manifest, request) if seeds else first
        outcome.record_plan(plan)
        if plan.blocked:
            _unseed(seeds)
            outcome.fail(EXIT_DRIFT, f"blocked by {len(plan.conflicts)} conflicts; nothing was written")
            return
        tx.apply(plan, new_versions=new_versions, verifiers=[s.verify for s in seeds])
    except (it.TransactionAborted, install_settings.SettingsError) as error:
        _unseed(seeds)
        outcome.fail(EXIT_RESTORED, f"{error}; the previous state was restored")
        return
    except OSError as error:  # seeding, or the first journal write, failed before any destination changed
        _unseed(seeds)
        if seeds:
            outcome.fail(EXIT_RESTORED, f"{error}; the seeded settings were removed and the previous state kept")
        else:
            outcome.fail(EXIT_USAGE, f"installer storage cannot be used: {error}; nothing was changed")
        return

    seeded = {s.harness for s in seeds}
    for harness, requirements in sorted(plan.settings.items()):
        report = install_settings.check_settings(requirements)
        outcome.settings.append(_settings_json(harness, dataclasses.replace(report, seeded=harness in seeded)))
    changed = len(plan.changes)
    target = plan.current_after or "-"
    switched = f"current {plan.current_before} -> {target}" if plan.changes_current and plan.current_before \
        else f"current {target}"
    outcome.messages.append(f"{outcome.command}: {changed} changes applied to "
                            f"{', '.join(plan.harnesses) or 'no harness'} ({switched})")


@dataclasses.dataclass(frozen=True)
class _Seed:
    """A settings file this transaction created, verified before commit and removed on failure."""

    harness: str
    requirements: SettingsRequirements
    digest: str
    created_parent: bool

    def verify(self) -> list[str]:
        path = self.requirements.destination
        try:
            status = os.lstat(path)
        except OSError:
            return [f"{path}: the seeded settings file is missing"]
        if not stat.S_ISREG(status.st_mode) or stat.S_IMODE(status.st_mode) != install_settings.PRIVATE_FILE_MODE:
            return [f"{path}: the seeded settings file is not a private regular file"]
        if install_settings.digest(path) != self.digest:
            return [f"{path}: the seeded settings differ from {self.requirements.seed_source}"]
        if not install_settings.check_settings(self.requirements).healthy:
            return [f"{path}: the seeded settings lack required rules"]
        return []


def _seed(harness: str, requirements: SettingsRequirements, seeds: list[_Seed]) -> None:
    destination = requirements.destination
    created_parent = not os.path.lexists(destination.parent)
    absent = not os.path.lexists(destination)
    digest = install_settings.digest(requirements.seed_source)
    try:
        report = install_settings.ensure_settings(requirements)
    except install_settings.SettingsError:
        if absent:
            seeds.append(_Seed(harness, requirements, digest, created_parent))
        raise
    if report.seeded:
        seeds.append(_Seed(harness, requirements, digest, created_parent))


def _unseed(seeds: Sequence[_Seed]) -> None:
    """Remove seeded files still holding exactly the seed; anything else is the user's."""
    for seed in seeds:
        path = seed.requirements.destination
        with contextlib.suppress(OSError, install_settings.SettingsError):
            if stat.S_ISREG(os.lstat(path).st_mode) and install_settings.digest(path) == seed.digest:
                os.unlink(path)
        if seed.created_parent:
            with contextlib.suppress(OSError):
                os.rmdir(path.parent)


# ---------------------------------------------------------------- diagnostics


def _report_state(outcome: Outcome, paths: Paths, manifest: Manifest,
                  selected: Sequence[str], writer: it.Writer | None) -> None:
    """Fill revisions, per-harness health and settings for `selected`, reading only."""
    actual = _current_revision(paths)
    outcome.harnesses = list(selected)
    outcome.revision.update({
        "installer": writer.revision if writer else None,
        "expected": manifest.current,
        "actual": actual,
        "retained_versions": len(manifest.versions),
    })
    installed = tuple(h for h in selected if h in manifest.harnesses)
    plan = _plan(paths, manifest, ip.Request(install=installed)) if installed else None
    current_problem = None
    if manifest.current is not None and actual != manifest.current:
        current_problem = f"{paths.current}: does not link to version {manifest.current}"

    for harness in selected:
        record = manifest.harnesses.get(harness)
        if record is None:
            outcome.health[harness] = {"mode": "uninstalled", "revision": None, "source": None,
                                       "healthy": None, "problems": []}
            continue
        assert plan is not None
        problems = [f"{c.kind}: {c.path or '-'}: {c.detail}" for c in plan.conflicts if c.harness == harness]
        problems += [f"{a.kind}: {a.path}" + (f" ({a.reason})" if a.reason else "")
                     for a in plan.changes if a.harness == harness]
        if record.mode == "stable" and current_problem:
            problems.append(current_problem)
        requirements = plan.settings.get(harness)
        if requirements is not None:
            report = install_settings.check_settings(requirements)
            outcome.settings.append(_settings_json(harness, report))
            if not report.healthy:
                problems.append(f"settings: {requirements.destination} does not meet the suite's requirements")
        outcome.health[harness] = {
            "mode": record.mode,
            "revision": manifest.current if record.mode == "stable" else None,
            "source": record.source,
            "healthy": not problems,
            "problems": problems,
        }


def _report_pending(outcome: Outcome, paths: Paths) -> None:
    pending = it.pending_recovery(paths)
    if pending is None:
        return
    outcome.pending_recovery = {
        "journal": str(pending.journal),
        "writer": pending.writer.to_json() if pending.writer else None,
        "phase": pending.phase,
        "affected": list(pending.affected),
        "error": pending.error,
    }
    if pending.error:
        outcome.fail(EXIT_MANUAL, f"an unfinished transaction cannot be read: {pending.error}")
    elif outcome.command == "check":
        outcome.fail(EXIT_DRIFT, "an unfinished transaction is pending; run agent-suite recover, or any repair "
                                 "or install, to finish it with the installer that wrote it")


def _settings_json(harness: str, report: install_settings.SettingsReport) -> dict[str, Any]:
    return {
        "harness": harness,
        "path": str(report.destination),
        "state": report.state,
        "seeded": report.seeded,
        "healthy": report.healthy,
        "missing_deny": list(report.missing_deny),
        "missing_hooks": [{"event": h.event, "matcher": h.matcher, "command": h.command}
                          for h in report.missing_hooks],
        "remediation": install_settings.remediation(report),
    }


# ---------------------------------------------------------------- helpers


def _read_manifest(paths: Paths) -> Manifest:
    try:
        return install_state.read_manifest(paths) or install_state.empty_manifest()
    except install_state.StateError as error:
        raise _Stop(EXIT_USAGE, _state_help(error)) from None


def _state_help(error: Exception) -> str:
    return f"{error}; nothing was changed. Restore the file from a backup or remove the installation state by hand"


def _plan(paths: Paths, manifest: Manifest, request: ip.Request) -> ip.Plan:
    try:
        return ip.plan(paths, manifest, request)
    except ValueError as error:
        raise _Stop(EXIT_USAGE, str(error)) from None


def _new_versions(manifest: Manifest, version: MaterializedVersion) -> dict[str, VersionRecord]:
    if version.provenance not in install_state.PROVENANCES:
        raise _Stop(EXIT_USAGE, f"unknown provenance {version.provenance!r}")
    recorded = manifest.versions.get(version.sha)
    if recorded is not None and (recorded.provenance == "upstream" or version.provenance == "local"):
        return {}  # never downgrade upstream provenance to local
    return {version.sha: VersionRecord(version.provenance)}


def _current_revision(paths: Paths) -> str | None:
    try:
        text = os.readlink(paths.current)
    except OSError:
        return None
    target = Path(text)
    if target.parent == paths.versions and len(target.name) == 40:
        return target.name
    return None


if __name__ == "__main__":
    sys.exit(main())
