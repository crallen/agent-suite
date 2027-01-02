#!/usr/bin/env python3
"""The agent-suite installer commands.

    install.py install [--harness NAME]... [--revision REV] [--lock-file PATH] [--dotfiles-root PATH]
                       [--dry-run] [--json]
    install.py repair [--harness NAME]... [--lock-file PATH] [--dotfiles-root PATH] [--dry-run] [--json]
    install.py uninstall --harness NAME [--harness NAME]... [--lock-file PATH] [--dry-run] [--json]
    install.py check [--harness NAME]... [--lock-file PATH] [--dotfiles-root PATH] [--json]
    install.py status [--harness NAME]... [--lock-file PATH] [--dotfiles-root PATH] [--upstream] [--json]
    install.py update [--lock-file PATH] [--dry-run] [--json]
    install.py rollback [--revision SHA] [--lock-file PATH] [--dry-run] [--json]
    install.py versions [--lock-file PATH] [--upstream] [--json]
    install.py prune [--lock-file PATH] [--dry-run] [--json]
    install.py dev enable NAME --source PATH [--lock-file PATH] [--dry-run] [--json]
    install.py dev disable NAME [--lock-file PATH] [--dry-run] [--json]
    install.py dev status [--harness NAME]... [--lock-file PATH] [--json]
    install.py recover [--lock-file PATH] [--json]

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

Versions. `update` resolves the upstream default branch once, verifies
and stages the candidate, and hands the transaction to that exact
candidate's installer when it supports the recorded state, promoting the
`cli` link only after it succeeds (`install_launcher`); a dry run plans from
the candidate's static content and never runs its code. `install --revision`
or `--lock-file` installs that exact version the same way. `rollback` and
`prune` run in the installed CLI and work offline. `--lock-file` writes the
pin only after verification, inside the same transaction, and only for a
version with `upstream` provenance; a `local` one must pass the ancestry
check first. The lock file is never staged or committed. Only `update`,
`--upstream` and a pin needing that ancestry check reach the network.

The version, launcher and development modules build on this one, so they
are imported where a command needs them rather than at the top.

Claude settings follow one rule: install and repair seed an absent settings
file and verify what they seeded inside the transaction; a pre-existing file
is never changed, and its missing rules are printed as remediation while the
command still succeeds. `check` reports the same gap and exits 1. Output
names paths and the suite's own requirements, never a settings file's
contents.

Legacy migration. `--dotfiles-root` names the dotfiles checkout whose Stow
packages once linked the suite into each harness; it is the only evidence
`install_migration` accepts. With it, install and repair adopt every legacy
link whose chain it proves, remove proven stale Codex links, and move Claude
settings the package held into a private local file, keeping a private backup
under `$XDG_STATE_HOME/agent-suite/backups/<transaction>/` that pruning never
touches. The adoptions are listed in the normal output, and `--dry-run`
previews them. A folded harness root, or a Claude skills or agents link that
reaches personal or unverifiable children, stops the whole selected plan
before any harness changes and prints the manual steps; so does an unproven
stale link into the dotfiles root, which is left in place. Dangling legacy
links of unselected harnesses are reported, never adopted. `check` and
`status` report the same findings and change nothing. Without the option, a
legacy link is an ordinary conflict.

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

import install_lock
import install_migration as im
import install_plan as ip
import install_settings
import install_state
import install_transaction as it
from install_harnesses import InventoryError, SettingsRequirements, describe
from install_state import HARNESSES, Manifest, Paths, VersionRecord

EXIT_OK = 0
EXIT_DRIFT = 1
EXIT_USAGE = 2
EXIT_RESTORED = 3
EXIT_MANUAL = 4

# Kinds of issue a report distinguishes.
PIN_DRIFT = "pin-drift"                    # the pin names another version than the installed one
MISSING_CONTENT = "missing-content"        # the current version directory is missing or changed
NEW_LINK = "new-link"                      # the source has an entry the harness lacks
REMOVED_LINK = "removed-link"              # the harness has a managed entry the source dropped
DRIFT = "drift"                            # any other repairable difference
OWNERSHIP_CONFLICT = "ownership-conflict"  # something not the suite's at a path it needs
BROKEN_OVERRIDE = "broken-override"        # a development checkout that is missing or invalid
INCOMPLETE_TRANSACTION = "incomplete-transaction"
LEGACY_DANGLING = "legacy-dangling"        # a dangling legacy link of an unselected harness, never adopted


@dataclasses.dataclass(frozen=True)
class MaterializedVersion:
    """A version directory already present under the version store, and how it was obtained."""

    sha: str
    provenance: str  # "upstream" or "local"
    digest: str  # the version directory's tree digest, "sha256:<hex>"


@dataclasses.dataclass(frozen=True)
class Services:
    """What commands reach beyond local state: the revision store and other installers. Tests replace them."""

    revision_store: Callable[[Paths], Any]  # Paths -> install_versions.RevisionStore
    run_installer: Callable[..., int]       # install_launcher.run_installer


def default_services() -> Services:
    import install_launcher
    import install_versions as iv
    return Services(revision_store=iv.RevisionStore, run_installer=install_launcher.run_installer)


@dataclasses.dataclass(frozen=True)
class Context:
    """One invocation: where state lives, who is running, and what it was handed."""

    paths: Paths
    environ: Mapping[str, str]
    version: MaterializedVersion | None
    writer: it.Writer | None
    services: Services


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
    pin: dict[str, Any] | None = None
    versions: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    issues: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    messages: list[str] = dataclasses.field(default_factory=list)
    errors: list[str] = dataclasses.field(default_factory=list)
    migration: dict[str, Any] | None = None  # legacy recognition, with --dotfiles-root
    # Set when another installer ran the operation and already reported it.
    delegated: bool = False

    def fail(self, exit_code: int, message: str) -> None:
        self.exit_code = max(self.exit_code, exit_code)
        self.errors.append(message)

    def issue(self, kind: str, detail: str, harness: str | None = None) -> None:
        self.issues.append({"kind": kind, "harness": harness, "detail": detail})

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
            "pin": self.pin,
            "versions": self.versions,
            "issues": self.issues,
            "messages": self.messages,
            "errors": self.errors,
            "migration": self.migration,
        }

    def text(self) -> list[str]:
        lines = []
        for key in ("installer", "cli", "expected", "actual", "pinned", "installed", "candidate", "upstream",
                    "retained_versions"):
            if key in self.revision:
                lines.append(f"{key.replace('_', ' ')}: {self.revision[key] if self.revision[key] is not None else '-'}")
        if self.pending_recovery is not None:
            pending = self.pending_recovery
            lines.append(f"pending recovery: {pending['journal']} ({pending['phase'] or 'unreadable'}, "
                         f"{len(pending['affected'])} paths)")
        for harness, record in self.health.items():
            state = {True: "healthy", False: "unhealthy", None: ""}[record["healthy"]]
            lines.append(" ".join(filter(None, [f"{harness}:", record["mode"], record.get("revision"), state])))
            if record.get("source"):
                dirty = {True: ", uncommitted changes", False: "", None: ""}[record.get("dirty")]
                lines.append(f"  source: {record['source']}{dirty}")
            lines.extend(f"  {problem}" for problem in record["problems"])
        for version in self.versions:
            marks = ", ".join(version.get("marks", []) + list(version["reasons"]))
            lines.append(f"{version['action']} {version['revision']} {version.get('provenance') or '-'}"
                         + (f" ({marks})" if marks else ""))
        for issue in self.issues:
            lines.append(f"{issue['kind']}: {issue['detail']}")
        for action in self.actions:
            reason = f" ({action['reason']})" if action["reason"] else ""
            lines.append(f"{action['kind']} {action['harness']} {action['path']}{reason}")
        for conflict in self.conflicts:
            lines.append(f"conflict {conflict['kind']} {conflict['harness']} {conflict['path'] or '-'}: "
                         f"{conflict['detail']}")
        for line in _migration_text(self.migration):
            lines.append(line)
        for report in self.settings:
            if report["seeded"]:
                lines.append(f"seeded {report['path']} from the suite defaults")
            lines.extend(report["remediation"])
        lines.extend(self.messages)
        return lines


# ---------------------------------------------------------------- entry points


def run(argv: Sequence[str], *, environ: Mapping[str, str],
        version: MaterializedVersion | None = None, writer: it.Writer | None = None,
        stdout: TextIO | None = None, stderr: TextIO | None = None, services: Services | None = None) -> int:
    """Run one command and return its exit code.

    `version` is the materialized version `install` or `update` activates,
    handed over by a bootstrap or an installed CLI, and `writer` the
    installer identity that journals a mutation. The bootstrap supplies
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

    command = args.command if args.command != "dev" else f"dev {args.dev_command}"
    outcome = Outcome(command=command, dry_run=getattr(args, "dry_run", False))
    try:
        paths = install_state.resolve_paths(environ)
        context = Context(paths, environ, version, writer, services or default_services())
        with _guard(outcome):
            COMMANDS[args.command](outcome, args, context)
    except _Stop as stop:
        outcome.fail(stop.exit_code, str(stop))
    except install_state.PathConfigError as error:
        outcome.fail(EXIT_USAGE, str(error))
    return _emit(outcome, args.json, stdout, stderr)


def main() -> int:
    return run(sys.argv[1:], environ=os.environ)


def _emit(outcome: Outcome, as_json: bool, stdout: TextIO, stderr: TextIO) -> int:
    if outcome.delegated:  # the installer that ran the operation printed its own report
        for message in outcome.messages:
            print(f"agent-suite: {message}", file=stderr)
        for error in outcome.errors:
            print(f"agent-suite: error: {error}", file=stderr)
        return outcome.exit_code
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

    output = argparse.ArgumentParser(add_help=False)
    output.add_argument("--json", action="store_true", help="print machine-readable output")
    planned = argparse.ArgumentParser(add_help=False, parents=[output])
    planned.add_argument("--dry-run", action="store_true", help="plan and report without writing anything")
    pinned = argparse.ArgumentParser(add_help=False)
    pinned.add_argument("--lock-file", metavar="PATH", help="the pin file to verify against or update")
    recovering = argparse.ArgumentParser(add_help=False)
    recovering.add_argument("--lock-file", metavar="PATH",
                            help="the pin file an interrupted transaction changed; recovery restores no other")
    legacy = argparse.ArgumentParser(add_help=False)
    legacy.add_argument("--dotfiles-root", metavar="PATH",
                        help="the dotfiles checkout whose legacy links to adopt or report")
    upstream = argparse.ArgumentParser(add_help=False)
    upstream.add_argument("--upstream", action="store_true",
                          help="also fetch the upstream default branch and report it")

    parser = _Parser(prog="agent-suite", description="Install and verify the agent suite.")
    commands = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)
    install = commands.add_parser("install", parents=[mutating, pinned, legacy],
                                  help="install selected harnesses (default: the installed ones, or all on a fresh machine)")
    install.add_argument("--revision", metavar="REV", help="install this commit, branch or tag")
    commands.add_parser("repair", parents=[mutating, recovering, legacy],
                        help="reconcile installed harnesses against their active source")
    commands.add_parser("uninstall", parents=[mutating, recovering],
                        help="remove verified suite entries of the selected harnesses")
    commands.add_parser("check", parents=[common, pinned, legacy], help="verify installed harnesses without repairing")
    commands.add_parser("status", parents=[common, pinned, upstream, legacy],
                        help="report modes, revisions, health and recovery")
    commands.add_parser("update", parents=[planned, pinned],
                        help="activate the upstream default branch and move the pin to it")
    rollback = commands.add_parser("rollback", parents=[planned, pinned],
                                   help="return to the previous, or a named, retained stable version")
    rollback.add_argument("--revision", metavar="SHA", help="the full commit ID of a retained version")
    commands.add_parser("versions", parents=[output, pinned, upstream],
                        help="list installed versions and what protects them")
    commands.add_parser("prune", parents=[planned, pinned], help="remove verified versions nothing needs")
    commands.add_parser("recover", parents=[output, recovering], help="finish an interrupted transaction")

    dev = commands.add_parser("dev", help="manage per-harness development overrides")
    actions = dev.add_subparsers(dest="dev_command", required=True, parser_class=_Parser)
    enable = actions.add_parser("enable", parents=[planned, recovering], help="point a harness at a suite checkout")
    enable.add_argument("harness", choices=HARNESSES)
    enable.add_argument("--source", required=True, metavar="PATH", help="the suite checkout to use")
    disable = actions.add_parser("disable", parents=[planned, recovering], help="return a harness to the stable version")
    disable.add_argument("harness", choices=HARNESSES)
    actions.add_parser("status", parents=[common, pinned],
                       help="report each harness's mode, source, revision and health")
    return parser


# ---------------------------------------------------------------- commands


def _install(outcome: Outcome, args: argparse.Namespace, ctx: Context) -> None:
    if ctx.version is None and (args.revision or args.lock_file):
        _install_exact(outcome, args, ctx)
        return
    manifest = _read_manifest(ctx.paths)
    version = ctx.version
    if version is not None and (args.revision or args.lock_file):
        version = _accept_handoff(args, ctx, manifest, version)
    _install_version(outcome, args, ctx, manifest, version)


def _install_version(outcome: Outcome, args: argparse.Namespace, ctx: Context, manifest: Manifest,
                     version: MaterializedVersion | None) -> None:
    paths = ctx.paths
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

    _mutate(outcome, args, paths, ctx.writer, request, new_versions=new_versions, seed=True)


def _install_exact(outcome: Outcome, args: argparse.Namespace, ctx: Context) -> None:
    """Install exactly the version `--revision` or the pin names, with an installer that supports the state."""
    import install_launcher

    manifest = _read_manifest(ctx.paths)
    pin = _read_pin(args, required=True)
    revision = args.revision or (pin.revision if pin else None)
    assert revision is not None
    version = _obtain(ctx, manifest, revision)
    if pin is not None:
        if version.sha != pin.revision:
            raise _Stop(EXIT_USAGE, f"{revision} is {version.sha}, but {_lock_path(args)} pins {pin.revision}; "
                                    "install never moves the pin, so use update or rollback")
        version = dataclasses.replace(version, provenance=_trust(ctx, manifest, version.sha, version.provenance))
    outcome.revision.update({"pinned": pin.revision if pin else None, "requested": version.sha})
    handed = MaterializedVersion(version.sha, version.provenance, version.digest)
    # A dry run plans here from the version's static content; only a real run hands over.
    if not args.dry_run and ctx.writer is not None:
        choice = install_launcher.choose_installer(ctx.paths, version.path, install_launcher.own_meta())
        if choice.installer == install_launcher.TARGET and version.sha != ctx.writer.revision:
            argv = ["install", *(f"--harness={h}" for h in args.harness),
                    *([f"--dotfiles-root={args.dotfiles_root}"] if args.dotfiles_root else [])]
            _hand_off(outcome, args, ctx, version, argv)
            return
        outcome.messages.append(choice.reason)
    _install_version(outcome, args, ctx, manifest, handed)


def _accept_handoff(args: argparse.Namespace, ctx: Context, manifest: Manifest,
                    version: MaterializedVersion) -> MaterializedVersion:
    """Check a handed-over version against `--revision` and the pin it is to be accepted as."""
    if args.revision and args.revision != version.sha:
        raise _Stop(EXIT_USAGE, f"--revision {args.revision} is not the version being installed, {version.sha}")
    pin = _read_pin(args, required=True)
    if pin is None:
        return version
    if pin.revision != version.sha:
        raise _Stop(EXIT_USAGE, f"{_lock_path(args)} pins {pin.revision}, not {version.sha}; "
                                "install never moves the pin, so use update or rollback")
    return dataclasses.replace(version, provenance=_trust(ctx, manifest, version.sha, version.provenance))


def _repair(outcome: Outcome, args: argparse.Namespace, ctx: Context) -> None:
    def request(manifest: Manifest) -> ip.Request:
        # Judged against recovered state: an interrupted first install restores to nothing installed.
        installed = [h for h in HARNESSES if h in manifest.harnesses]
        if not installed:
            raise _Stop(EXIT_USAGE, "no harness is installed; run install")
        missing = [h for h in args.harness if h not in manifest.harnesses]
        if missing:
            raise _Stop(EXIT_USAGE, f"not installed: {', '.join(missing)}; run install --harness for it")
        return ip.Request(install=tuple(args.harness) or tuple(installed))

    _read_manifest(ctx.paths)
    _mutate(outcome, args, ctx.paths, ctx.writer, request, new_versions={}, seed=True)


def _uninstall(outcome: Outcome, args: argparse.Namespace, ctx: Context) -> None:
    if not args.harness:
        raise _Stop(EXIT_USAGE, "uninstall needs --harness for each harness to remove")
    _read_manifest(ctx.paths)
    request = ip.Request(uninstall=tuple(args.harness))
    _mutate(outcome, args, ctx.paths, ctx.writer, lambda _: request, new_versions={}, seed=False)


def _check(outcome: Outcome, args: argparse.Namespace, ctx: Context) -> None:
    paths = ctx.paths
    manifest = _read_manifest(paths)
    _report_pending(outcome, paths)
    selected = tuple(args.harness) or tuple(h for h in HARNESSES if h in manifest.harnesses)
    found = _recognize(paths, manifest, selected or HARNESSES, _dotfiles(args), manifest.current)
    if not selected:
        outcome.fail(EXIT_DRIFT, "no harness is installed")
        return
    _report_state(outcome, paths, manifest, selected, ctx.writer, _read_pin(args, required=True), found)
    if found is not None and found.blocked:
        outcome.fail(EXIT_DRIFT, f"legacy migration is blocked by {len(found.blockers)} findings")
    for harness in selected:
        if outcome.health[harness]["healthy"] is None:
            outcome.fail(EXIT_DRIFT, f"{harness} is not installed")
        elif not outcome.health[harness]["healthy"]:
            outcome.fail(EXIT_DRIFT, f"{harness} is unhealthy")
    if any(issue["kind"] == PIN_DRIFT for issue in outcome.issues):
        outcome.fail(EXIT_DRIFT, "the installed version is not the pinned one")
    if not outcome.errors:
        outcome.messages.append(f"healthy: {', '.join(selected)}")


def _status(outcome: Outcome, args: argparse.Namespace, ctx: Context) -> None:
    manifest = _read_manifest(ctx.paths)
    _report_pending(outcome, ctx.paths)
    selected = tuple(args.harness) or HARNESSES
    found = _recognize(ctx.paths, manifest, selected, _dotfiles(args), manifest.current)
    _report_state(outcome, ctx.paths, manifest, selected, ctx.writer, _read_pin(args, required=False), found)
    if args.upstream:
        _report_upstream(outcome, ctx, manifest)


def _update(outcome: Outcome, args: argparse.Namespace, ctx: Context) -> None:
    """Activate the upstream default branch, handing the transaction to that exact candidate."""
    import install_launcher
    import install_versions as iv

    paths = ctx.paths
    manifest = _read_manifest(paths)
    if ctx.version is not None:  # handed over by the installed CLI: activate this exact version
        record = manifest.versions.get(ctx.version.sha)
        provenance = record.provenance if record is not None else ctx.version.provenance
        version = iv.Version(ctx.version.sha, provenance, paths.version(ctx.version.sha), ctx.version.digest)
        outcome.revision.update({"installed": manifest.current, "candidate": version.sha})
        _activate(outcome, args, ctx, version)
        return

    _report_pending(outcome, paths)
    pin = _read_pin(args, required=False)
    store = ctx.services.revision_store(paths)
    upstream = store.refresh()  # the one resolution of the default branch this update uses
    candidate = store.retrieve(upstream.sha, expected=upstream.sha, upstream=upstream)
    outcome.revision.update({"pinned": pin.revision if pin else None, "installed": manifest.current,
                             "candidate": candidate.sha, "upstream": upstream.sha,
                             "development": _development(manifest)})
    # Every installed stable harness is planned, so an unchanged revision still shows drift.
    stable = tuple(h for h, r in sorted(manifest.harnesses.items()) if r.mode == "stable")
    plan = iv.plan_activation(paths, manifest, candidate.sha, install=stable)
    outcome.record_plan(plan)
    outcome.pin = _pin_json(args, pin, candidate.sha)
    for harness, source in _development(manifest).items():
        outcome.messages.append(f"{harness} stays on its development checkout {source}")
    if plan.blocked:
        outcome.fail(EXIT_DRIFT, f"blocked by {len(plan.conflicts)} conflicts; nothing was written")
        return
    pin_moves = outcome.pin is not None and outcome.pin["changes"]
    if candidate.sha == manifest.current and not pin_moves and outcome.pending_recovery is None:
        recorded = manifest.versions[candidate.sha].digest
        if recorded != candidate.digest:
            outcome.fail(EXIT_DRIFT, f"up to date at {candidate.sha}, but its recorded digest {recorded} is not "
                                     f"the verified {candidate.digest}; reinstall with `python3 scripts/install.py "
                                     "install` from a checkout; nothing was changed")
            return
        if plan.changes or _linked_version(paths, paths.current) != manifest.current:
            outcome.fail(EXIT_DRIFT, f"up to date at {candidate.sha}, but the installation drifted "
                                     f"({len(plan.changes)} changes needed); run `agent-suite repair` to "
                                     "reconcile it; nothing was changed")
            return
        promoted = not args.dry_run and ctx.writer is not None and _finish_promotion(outcome, ctx, candidate.sha)
        rest = "only the CLI promotion was finished" if promoted else "nothing was changed"
        outcome.messages.append(f"up to date: {candidate.sha} is installed and healthy; {rest}")
        return
    if args.dry_run:
        outcome.messages.append(f"dry run: {len(plan.changes)} changes planned to activate {candidate.sha}; "
                                "nothing was written")
        return
    writer = _require_writer(ctx)
    choice = install_launcher.choose_installer(paths, candidate.path, install_launcher.own_meta())
    if choice.installer == install_launcher.TARGET and candidate.sha != writer.revision:
        argv = ["update", *(["--lock-file", str(_lock_path(args))] if args.lock_file else [])]
        _hand_off(outcome, args, ctx, candidate, argv)
        return
    outcome.messages.append(choice.reason)
    _activate(outcome, args, ctx, candidate)


def _rollback(outcome: Outcome, args: argparse.Namespace, ctx: Context) -> None:
    """Return offline to the previous, or a named, retained version, keeping the running CLI."""
    import install_versions as iv

    paths = ctx.paths
    manifest = _read_manifest(paths)
    target = iv.rollback_target(manifest, args.revision)
    version = iv.retained_version(paths, manifest, target)
    pin = _read_pin(args, required=False)
    if args.lock_file:
        version = dataclasses.replace(version, provenance=_recheck_for_pin(outcome, ctx, manifest, version.sha))
    outcome.revision.update({"pinned": pin.revision if pin else None, "installed": manifest.current,
                             "target": target, "development": _development(manifest)})
    outcome.pin = _pin_json(args, pin, target)
    if args.dry_run:
        _report_pending(outcome, paths)
        plan = iv.plan_activation(paths, manifest, target)
        outcome.record_plan(plan)
        if plan.blocked:
            outcome.fail(EXIT_DRIFT, f"blocked by {len(plan.conflicts)} conflicts")
        outcome.messages.append(f"dry run: {len(plan.changes)} changes planned to return to {target}; "
                                "nothing was written")
        return
    _activate(outcome, args, ctx, version)


def _versions(outcome: Outcome, args: argparse.Namespace, ctx: Context) -> None:
    import install_versions as iv

    paths, writer = ctx.paths, ctx.writer
    manifest = _read_manifest(paths)
    _report_pending(outcome, paths)
    pin = _read_pin(args, required=False)
    cli = _linked_version(paths, paths.cli)
    last_activated = {a.revision: a.activated_at for a in manifest.history}
    found = iv.survey(paths, manifest, writers=(writer.revision,) if writer else (),
                      pinned=pin.revision if pin else None)
    for status in found.versions:
        record = manifest.versions.get(status.sha)
        marks = [mark for mark, holds in (("current", status.sha == manifest.current), ("cli", status.sha == cli),
                                          ("pinned", pin is not None and status.sha == pin.revision),
                                          ("installer", writer is not None and status.sha == writer.revision))
                 if holds]
        outcome.versions.append({**status.to_json(), "reasons": list(dict.fromkeys(status.reasons)),
                                 "provenance": record.provenance if record else None,
                                 "last_activated": last_activated.get(status.sha), "marks": marks})
    outcome.revision.update({"installer": writer.revision if writer else None, "cli": cli,
                             "installed": manifest.current, "pinned": pin.revision if pin else None,
                             "development": _development(manifest), "retained_versions": len(manifest.versions)})
    if args.upstream:
        _report_upstream(outcome, ctx, manifest)


def _prune(outcome: Outcome, args: argparse.Namespace, ctx: Context) -> None:
    import install_versions as iv

    paths = ctx.paths
    manifest = _read_manifest(paths)
    pin = _read_pin(args, required=False)
    pinned = pin.revision if pin else None
    if args.dry_run:
        _report_pending(outcome, paths)
        found = iv.survey(paths, manifest, writers=(ctx.writer.revision,) if ctx.writer else (), pinned=pinned)
        outcome.versions = found.to_json()
        outcome.messages.append(f"dry run: {len(found.of(iv.REMOVE))} versions would be removed; "
                                "nothing was written")
        return
    with it.session(paths, _require_writer(ctx), lock_file=_lock_path(args)) as tx:
        found = iv.prune(tx, pinned=pinned)
    outcome.versions = found.to_json()
    outcome.messages.append(f"prune: removed {len(found.of(iv.REMOVE))} versions, "
                            f"forgot {len(found.of(iv.FORGET))} missing ones")


def _dev(outcome: Outcome, args: argparse.Namespace, ctx: Context) -> None:
    {"enable": _dev_enable, "disable": _dev_disable, "status": _dev_status}[args.dev_command](outcome, args, ctx)


def _dev_enable(outcome: Outcome, args: argparse.Namespace, ctx: Context) -> None:
    import install_dev

    checkout = install_dev.inspect_checkout(Path(os.path.abspath(args.source)))
    outcome.harnesses = [args.harness]
    if checkout.nested is not None:
        outcome.messages.append(f"warning: {checkout.nested.guidance}")
    if args.dry_run:
        plan = install_dev.plan_enable(ctx.paths, _read_manifest(ctx.paths), args.harness, checkout)
        _dev_dry_run(outcome, plan)
        return
    with it.session(ctx.paths, _require_writer(ctx), lock_file=_lock_path(args)) as tx:
        plan = install_dev.plan_enable(tx.paths, tx.manifest, args.harness, checkout)
        with _seeding(outcome, plan.settings) as seeds:
            change = install_dev.enable(tx, args.harness, checkout.root, verifiers=[s.verify for s in seeds])
    _dev_changed(outcome, change.plan, f"{args.harness} now uses {checkout.root}")


def _dev_disable(outcome: Outcome, args: argparse.Namespace, ctx: Context) -> None:
    import install_dev

    outcome.harnesses = [args.harness]
    if args.dry_run:
        manifest = _read_manifest(ctx.paths)
        record = manifest.harnesses.get(args.harness)
        if record is None or record.mode != "development":
            outcome.messages.append(f"{args.harness} is not in development; nothing to do")
            return
        _dev_dry_run(outcome, install_dev.plan_disable(ctx.paths, manifest, args.harness))
        return
    with it.session(ctx.paths, _require_writer(ctx), lock_file=_lock_path(args)) as tx:
        record = tx.manifest.harnesses.get(args.harness)
        settings = (install_dev.plan_disable(tx.paths, tx.manifest, args.harness).settings
                    if record is not None and record.mode == "development" else {})
        with _seeding(outcome, settings) as seeds:
            change = install_dev.disable(tx, args.harness, verifiers=[s.verify for s in seeds])
    _dev_changed(outcome, change.plan, f"{args.harness} is back on the stable version")


def _dev_dry_run(outcome: Outcome, plan: ip.Plan) -> None:
    outcome.record_plan(plan)
    if plan.blocked:
        outcome.fail(EXIT_DRIFT, f"blocked by {len(plan.conflicts)} conflicts")
    outcome.messages.append(f"dry run: {len(plan.changes)} changes planned; nothing was written")


def _dev_changed(outcome: Outcome, plan: ip.Plan | None, summary: str) -> None:
    if plan is None:
        outcome.messages.append(f"{summary}; nothing was changed")
        return
    outcome.record_plan(plan)
    outcome.messages.append(f"{summary}: {len(plan.changes)} changes applied; the pin is unchanged")


def _dev_status(outcome: Outcome, args: argparse.Namespace, ctx: Context) -> None:
    import install_dev

    paths = ctx.paths
    manifest = _read_manifest(paths)
    _report_pending(outcome, paths)
    pin = _read_pin(args, required=False)
    selected = tuple(args.harness) or HARNESSES
    outcome.harnesses = list(selected)
    outcome.revision.update({"installed": manifest.current, "pinned": pin.revision if pin else None,
                             "development": _development(manifest)})
    if pin is not None and pin.revision != manifest.current:
        outcome.issue(PIN_DRIFT, f"the pin names {pin.revision}, but {manifest.current or 'nothing'} is installed")
    for diagnosis in install_dev.diagnose(paths, manifest, selected):
        outcome.health[diagnosis.harness] = diagnosis.to_json()
        if diagnosis.health == install_dev.BROKEN_OVERRIDE:
            outcome.issue(BROKEN_OVERRIDE, "; ".join(diagnosis.problems), diagnosis.harness)
        if diagnosis.remedy:
            outcome.messages.append(diagnosis.remedy)


def _recover(outcome: Outcome, args: argparse.Namespace, ctx: Context) -> None:
    with _storage_errors():
        result = it.recover(ctx.paths, _require_writer(ctx), lock_file=_lock_path(args))
    outcome.messages.append({None: "no unfinished transaction",
                             "committed": "the unfinished transaction had committed; its journal was removed",
                             "restored": "the unfinished transaction was rolled back"}[result])


COMMANDS = {"install": _install, "repair": _repair, "uninstall": _uninstall, "check": _check,
            "status": _status, "update": _update, "rollback": _rollback, "versions": _versions,
            "prune": _prune, "dev": _dev, "recover": _recover}


# ---------------------------------------------------------------- versions and pins


def _obtain(ctx: Context, manifest: Manifest, revision: str) -> Any:
    """The verified version `revision` names: retained ones offline, anything else from upstream."""
    import install_versions as iv

    if revision in manifest.versions:
        return iv.retained_version(ctx.paths, manifest, revision)
    return ctx.services.revision_store(ctx.paths).retrieve(revision)


def _trust(ctx: Context, manifest: Manifest, sha: str, provenance: str) -> str:
    """`upstream`, after the ancestry check a `local` version needs before it may be pinned.

    That check fetches the upstream default branch: a `--lock-file`
    operation on a local version is the explicit request to query it.
    """
    import install_versions as iv

    recorded = manifest.versions.get(sha)
    if provenance == "upstream" or (recorded is not None and recorded.provenance == "upstream"):
        return "upstream"
    try:
        verified = ctx.services.revision_store(ctx.paths).retrieve(sha, expected=sha)
    except iv.RevisionRejected as error:
        raise install_lock.PinUntrusted(f"{error}; a local version is pinned only after it passes the "
                                        "ancestry check") from None
    install_lock.require_trusted(sha, verified.provenance)
    return verified.provenance


def _recheck_for_pin(outcome: Outcome, ctx: Context, manifest: Manifest, sha: str) -> str:
    """`upstream`, once a fresh fetch of the default branch shows `sha` on it, before the pin names it.

    A recorded `upstream` provenance is not enough while the upstream can be
    reached: the check runs again. Offline, rollback still works, on a
    recorded `upstream` provenance alone, and says so; a `local` version is
    never pinned without the check.
    """
    import install_versions as iv

    store = ctx.services.revision_store(ctx.paths)
    try:
        upstream = store.refresh()
    except iv.RevisionUnavailable:  # only an unreachable default branch counts as offline
        recorded = manifest.versions.get(sha)
        if recorded is None or recorded.provenance != "upstream":
            raise
        outcome.messages.append(f"the upstream cannot be reached, so {sha} is pinned on its recorded upstream "
                                "provenance without a fresh ancestry check")
        return "upstream"
    try:
        verified = store.retrieve(sha, expected=sha, upstream=upstream)
    except iv.RevisionRejected as error:
        raise install_lock.PinUntrusted(f"{error}; a version is pinned only after it passes the "
                                        "ancestry check") from None
    install_lock.require_trusted(sha, verified.provenance)
    return verified.provenance


def _activate(outcome: Outcome, args: argparse.Namespace, ctx: Context, version: Any) -> None:
    """Make `version` current in one transaction, writing the pin after verification when asked."""
    import install_versions as iv

    lock = _lock_path(args)
    with it.session(ctx.paths, _require_writer(ctx), lock_file=_lock_path(args)) as tx:
        change = None
        if lock is not None:
            recorded = tx.manifest.versions.get(version.sha)
            install_lock.require_trusted(version.sha, "upstream" if version.provenance == "upstream"
                                         else recorded.provenance if recorded else version.provenance)
            change = install_lock.plan_change(lock, install_lock.Pin(version.sha))
        transition = iv.activate(tx, version, pin=change)
    outcome.record_plan(transition.plan)
    if lock is not None:
        outcome.pin = {"path": str(lock), "revision": version.sha, "changes": change is not None}
    pinned = f"; {lock} now pins it" if change is not None else ""
    outcome.messages.append(f"{outcome.command}: {version.sha} is current, {len(transition.plan.changes)} "
                            f"changes applied{pinned}")


def _hand_off(outcome: Outcome, args: argparse.Namespace, ctx: Context, version: Any,
              argv: list[str]) -> None:
    """Run the operation in `version`'s own installer, then promote it to the CLI once it succeeded."""
    import install_launcher
    import install_versions as iv

    import install_bootstrap as ib

    writer = _require_writer(ctx)
    found = ib.tree_digest(version.path)
    if found != version.digest:  # checked again at use: nothing may change it between verification and running
        raise _Stop(EXIT_MANUAL, f"{version.path} no longer matches its verified digest ({found}, verified "
                                 f"{version.digest}); its installer was not run")
    # Record what this CLI established, so the handed-over installer finds the provenance it needs, and
    # mark the promotion pending, which keeps the candidate from pruning until it is settled.
    with it.session(ctx.paths, writer, lock_file=_lock_path(args)) as tx:
        try:
            recorded = install_state.record_provenance(tx.manifest, version.sha, version.provenance, version.digest)
        except ValueError as error:
            raise _Stop(EXIT_DRIFT, str(error)) from None
        tx.record(dataclasses.replace(recorded, promotion=version.sha))
    outcome.delegated = True
    code = ctx.services.run_installer(version.path, [*argv, *(["--json"] if args.json else [])], ctx.environ,
                                      handoff=version.sha)
    outcome.exit_code = code
    if code != EXIT_OK:
        install_launcher.settle_promotion(ctx.paths, writer, version.sha)
        outcome.messages.append(f"the installer of {version.sha} exited {code}; the CLI stays at {writer.revision}")
        return
    problems = install_launcher.promote_cli(ctx.paths, _read_manifest(ctx.paths), version.sha,
                                            keep=iv.KEEP_PREVIOUS)
    if problems:  # still pending: the next update retries it
        outcome.messages.extend(f"the CLI stays at {writer.revision}: {problem}" for problem in problems)
    else:
        install_launcher.settle_promotion(ctx.paths, writer, version.sha)
        outcome.messages.append(f"the CLI now runs the installer of {version.sha}")


def _finish_promotion(outcome: Outcome, ctx: Context, sha: str) -> bool:
    """Promote the already-active version `sha` to the CLI when an earlier hand-off stopped before doing so.

    Only the version state records as pending promotion is promoted: a CLI
    left on a newer installer after a rollback is never demoted. A pending
    marker naming anything but `current` is stale and is dropped. Returns
    whether it promoted.
    """
    import install_bootstrap as ib
    import install_launcher
    import install_versions as iv

    paths = ctx.paths
    pending = _read_manifest(paths).promotion
    if pending is None:
        return False
    writer = _require_writer(ctx)
    if pending != sha:
        install_launcher.settle_promotion(paths, writer, pending)
        return False
    try:
        points = ib.inspect_entry_points(paths, sha, (paths.version(sha) / ib.LAUNCHER_SOURCE).read_bytes())
    except (ib.BootstrapError, OSError) as error:
        outcome.messages.append(f"the CLI was not checked against {sha}: {error}")
        return False
    if points.create_cli or points.replace_cli or points.create_launcher or points.replace_launcher:
        problems = install_launcher.promote_cli(paths, _read_manifest(paths), sha, keep=iv.KEEP_PREVIOUS)
        if problems:
            outcome.messages.extend(f"the CLI stays at {_linked_version(paths, paths.cli)}: {problem}"
                                    for problem in problems)
            return False
        outcome.messages.append(f"the CLI now runs the installer of {sha}")
    install_launcher.settle_promotion(paths, writer, sha)
    return points.create_cli or points.replace_cli or points.create_launcher or points.replace_launcher


def _report_upstream(outcome: Outcome, ctx: Context, manifest: Manifest) -> None:
    upstream = ctx.services.revision_store(ctx.paths).refresh()
    outcome.revision["upstream"] = upstream.sha
    if upstream.sha != manifest.current:
        outcome.messages.append(f"the upstream default branch is at {upstream.sha}; run update to install it")


def _read_pin(args: argparse.Namespace, *, required: bool) -> install_lock.Pin | None:
    lock = _lock_path(args)
    if lock is None:
        return None
    if not os.path.lexists(lock):
        if required:
            raise _Stop(EXIT_USAGE, f"{lock}: no pin file there")
        return None
    return install_lock.read_pin(lock)


def _lock_path(args: argparse.Namespace) -> Path | None:
    value = getattr(args, "lock_file", None)
    return Path(os.path.abspath(value)) if value else None


def _pin_json(args: argparse.Namespace, pin: install_lock.Pin | None, revision: str) -> dict[str, Any] | None:
    lock = _lock_path(args)
    if lock is None:
        return None
    before = pin.revision if pin else None
    return {"path": str(lock), "before": before, "revision": revision, "changes": before != revision}


def _development(manifest: Manifest) -> dict[str, str]:
    return {h: r.source for h, r in sorted(manifest.harnesses.items()) if r.mode == "development" and r.source}


def _require_writer(ctx: Context) -> it.Writer:
    if ctx.writer is None:
        raise _Stop(EXIT_USAGE, "the installer identity is unknown, so no transaction can be journaled; "
                                "run the installer through its bootstrap")
    return ctx.writer


@contextlib.contextmanager
def _guard(outcome: Outcome) -> Iterator[None]:
    """Turn the errors of the version, pin and override modules into exit codes."""
    import install_bootstrap as ib

    try:
        yield
    except ib.BootstrapError as error:  # version, development and dispatch errors carry their exit code
        plan = getattr(error, "plan", None)
        if plan is not None:
            outcome.record_plan(plan)
        raise _Stop(error.exit_code, str(error)) from None
    except (install_lock.PinUntrusted, install_lock.PinConflict) as error:
        raise _Stop(EXIT_DRIFT, str(error)) from None
    except install_lock.PinError as error:
        raise _Stop(EXIT_USAGE, str(error)) from None
    except install_settings.SettingsError as error:  # seeding failed; the seeds were removed
        raise _Stop(EXIT_RESTORED, f"{error}; the previous state was restored") from None
    except it.TransactionAborted as error:
        raise _Stop(EXIT_RESTORED, f"{error}; the previous state was restored") from None
    except it.RecoveryError as error:
        raise _Stop(EXIT_MANUAL, str(error)) from None
    except install_state.LockHeldError as error:
        raise _Stop(EXIT_USAGE, str(error)) from None
    except install_state.StateError as error:
        raise _Stop(EXIT_USAGE, _state_help(error)) from None
    except OSError as error:  # a transaction restores its own failures, so this came before any change
        raise _Stop(EXIT_USAGE, f"installer storage cannot be used: {error}; nothing was changed") from None


# ---------------------------------------------------------------- mutation


def _mutate(outcome: Outcome, args: argparse.Namespace, paths: Paths, writer: it.Writer | None,
            request: Callable[[Manifest], ip.Request], *, new_versions: Mapping[str, VersionRecord],
            seed: bool) -> None:
    """Plan and apply `request(manifest)`, with the manifest read after any recovery."""
    dotfiles = _dotfiles(args)
    if args.dry_run or writer is None:  # no recovery will run, so judge the recorded state
        unrecovered = request(_read_manifest(paths))
        if args.dry_run:
            _dry_run(outcome, paths, unrecovered, seed, dotfiles)
            return
        raise _Stop(EXIT_USAGE, "the installer identity is unknown, so no transaction can be journaled; "
                                "run the installer through its bootstrap")
    with _storage_errors():
        with it.session(paths, writer, lock_file=_lock_path(args)) as tx:
            _transact(outcome, paths, tx, request(tx.manifest), new_versions, seed, dotfiles)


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


def _unprotected_migration(requirements: SettingsRequirements, package: Path, prior: str) -> str | None:
    """Why migrating `package` into an absent settings destination must wait; None when it may go ahead.

    An absent destination would otherwise be seeded with the suite's
    required rules, so a package copy lacking them would leave the machine
    less protected than a plain install. A destination that already
    reached the package through a link keeps its content, with the gaps
    reported as remediation, like any existing settings file.
    """
    if prior != "missing":
        return None
    report = install_settings.check_settings(dataclasses.replace(requirements, destination=package))
    if report.healthy:
        return None
    missing = [*report.missing_deny, *(f"hook {h.event}" for h in report.missing_hooks)]
    detail = ", ".join(missing) or f"it is {report.state}"
    return (f"{package} lacks settings the suite requires ({detail}), and would become "
            f"{requirements.destination} without them. Add them to {package}, or move it aside so the suite "
            "seeds its defaults, then rerun; nothing was written")


def _dry_run(outcome: Outcome, paths: Paths, request: ip.Request, seed: bool, dotfiles: Path | None) -> None:
    manifest = _read_manifest(paths)
    _report_pending(outcome, paths)
    plan, found = _legacy_plan(paths, manifest, request, dotfiles)
    if found is not None:
        _report_migration(outcome, found)
        if found.blocked:
            _block(outcome, plan, found, written=False)
            return
    outcome.record_plan(plan)
    migrating = found.settings if found is not None and seed else None
    if seed:
        for harness, requirements in sorted(plan.settings.items()):
            report = install_settings.check_settings(requirements)
            entry = _settings_json(harness, report)
            if migrating is not None and requirements.destination == migrating.destination:
                entry["remediation"] = [f"{report.destination}: would become a private local copy of "
                                        f"{migrating.package}, backed up under {paths.backups}"]
                gap = (install_settings.package_problem(migrating.package)
                       or _unprotected_migration(requirements, migrating.package, migrating.prior))
                if gap is not None:
                    outcome.fail(EXIT_DRIFT, gap)
            elif report.state == install_settings.ABSENT:
                entry["remediation"] = [f"{report.destination}: would be seeded from the suite defaults"]
            outcome.settings.append(entry)
    if plan.blocked:
        outcome.fail(EXIT_DRIFT, f"blocked by {len(plan.conflicts)} conflicts")
    if outcome.pending_recovery is not None:
        outcome.messages.append("the next real run recovers the unfinished transaction before this plan")
    outcome.messages.append(f"dry run: {len(plan.changes)} changes planned; nothing was written")


def _transact(outcome: Outcome, paths: Paths, tx: it.Session, request: ip.Request,
              new_versions: Mapping[str, VersionRecord], seed: bool, dotfiles: Path | None) -> None:
    first, found = _legacy_plan(paths, tx.manifest, request, dotfiles)
    if found is not None:
        _report_migration(outcome, found)
        if found.blocked:  # stop the whole selected plan before any harness changes
            _block(outcome, first, found, written=True)
            return
    outcome.record_plan(first)
    if first.blocked:
        outcome.fail(EXIT_DRIFT, f"blocked by {len(first.conflicts)} conflicts; nothing was written")
        return

    # Legacy package settings become a local file inside the transaction;
    # they are never seeded over.
    migration = None
    if seed and found is not None and found.settings is not None and im.CLAUDE in first.settings:
        legacy = found.settings
        problem = install_settings.package_problem(legacy.package)
        gap = (problem and f"{problem}; nothing was written") or _unprotected_migration(
            first.settings[im.CLAUDE], legacy.package, legacy.prior)
        if gap is not None:
            outcome.fail(EXIT_DRIFT, gap)
            return
        try:
            migration = install_settings.Migration.observe(legacy.destination, legacy.package,
                                                           legacy.prior, legacy.link_text)
        except install_settings.SettingsError as error:
            outcome.fail(EXIT_DRIFT, f"{error}; nothing was written")
            return

    # Settings are seeded before the final plan, so a seed that creates
    # ~/.claude does not invalidate a planned directory creation; the
    # transaction then verifies exactly the files it seeded.
    seeds: list[_Seed] = []
    try:
        if seed:
            for harness, requirements in sorted(first.settings.items()):
                if migration is None or requirements.destination != migration.destination:
                    _seed(harness, requirements, seeds)
        plan = _plan(paths, tx.manifest, request, found) if seeds else first
        outcome.record_plan(plan)
        if plan.blocked:
            _unseed(seeds)
            outcome.fail(EXIT_DRIFT, f"blocked by {len(plan.conflicts)} conflicts; nothing was written")
            return
        tx.apply(plan, new_versions=new_versions, verifiers=[s.verify for s in seeds], settings=migration)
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

    if migration is not None and tx.transaction is not None:
        backup = migration.backup(paths.backups, tx.transaction)
        outcome.messages.append(f"settings: {migration.destination} is now a private local copy of "
                                f"{migration.package}, which was removed; its backup is {backup}, "
                                "kept until you delete it")
        if outcome.migration is not None:
            outcome.migration["settings_backup"] = str(backup)
    adopted = [a for a in plan.changes if a.kind in (ip.ADOPT, ip.ADOPT_DIRECTORY)]
    if adopted:
        outcome.messages.append(f"adopted {len(adopted)} legacy entries verified through {dotfiles}")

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


@contextlib.contextmanager
def _seeding(outcome: Outcome, settings: Mapping[str, SettingsRequirements]) -> Iterator[list[_Seed]]:
    """Seed absent settings files for the transaction run inside, as install and repair do.

    The transaction verifies each seeded file through the yielded seeds'
    `verify`; if it does not commit, the seeds are removed again. After it
    commits, each harness's settings are reported.
    """
    seeds: list[_Seed] = []
    try:
        for harness, requirements in sorted(settings.items()):
            _seed(harness, requirements, seeds)
        yield seeds
    except BaseException:
        _unseed(seeds)
        raise
    seeded = {s.harness for s in seeds}
    for harness, requirements in sorted(settings.items()):
        report = install_settings.check_settings(requirements)
        outcome.settings.append(_settings_json(harness, dataclasses.replace(report, seeded=harness in seeded)))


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


def _report_state(outcome: Outcome, paths: Paths, manifest: Manifest, selected: Sequence[str],
                  writer: it.Writer | None, pin: install_lock.Pin | None = None,
                  found: im.Recognition | None = None) -> None:
    """Fill revisions, per-harness health, settings and issues for `selected`, reading only."""
    import install_dev

    if found is not None:
        _report_migration(outcome, found)
        if found.blocked:
            found = None  # nothing is vouched for; plan as without legacy evidence

    actual = _current_revision(paths)
    outcome.harnesses = list(selected)
    outcome.revision.update({
        "installer": writer.revision if writer else None,
        "cli": _linked_version(paths, paths.cli),
        "expected": manifest.current,
        "actual": actual,
        "pinned": pin.revision if pin else None,
        "development": _development(manifest),
        "retained_versions": len(manifest.versions),
    })
    if outcome.pending_recovery is not None:
        outcome.issue(INCOMPLETE_TRANSACTION, f"an unfinished transaction is journaled at {paths.journal}")
    if pin is not None and pin.revision != manifest.current:
        outcome.issue(PIN_DRIFT, f"the pin names {pin.revision}, but {manifest.current or 'nothing'} is installed")
    installed = tuple(h for h in selected if h in manifest.harnesses)
    plan = _plan(paths, manifest, ip.Request(install=installed), found) if installed else None
    current_problem = None
    if manifest.current is not None and actual != manifest.current:
        current_problem = f"{paths.current}: does not link to version {manifest.current}"
    if manifest.current is not None and any(manifest.harnesses.get(h) and manifest.harnesses[h].mode == "stable"
                                            for h in selected):
        missing = _content_problem(paths, manifest, manifest.current)
        if missing:
            outcome.issue(MISSING_CONTENT, missing)
            current_problem = "; ".join(filter(None, [current_problem, missing]))
        elif current_problem:
            outcome.issue(DRIFT, current_problem)
    diagnoses = {d.harness: d for d in install_dev.diagnose(
        paths, manifest, [h for h in installed if manifest.harnesses[h].mode == "development"])}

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
        diagnosis = diagnoses.get(harness)
        _classify(outcome, harness, plan, diagnosis)
        checkout = diagnosis.checkout if diagnosis is not None else None
        outcome.health[harness] = {
            "mode": record.mode,
            "revision": manifest.current if record.mode == "stable" else checkout.revision if checkout else None,
            "source": record.source,
            "branch": checkout.branch if checkout else None,
            "dirty": checkout.dirty if checkout else None,
            "healthy": not problems,
            "problems": problems,
        }


def _classify(outcome: Outcome, harness: str, plan: ip.Plan, diagnosis: Any) -> None:
    """Sort one harness's conflicts and changes into the issue kinds a report distinguishes."""
    if diagnosis is not None and diagnosis.health == "broken-override":
        outcome.issue(BROKEN_OVERRIDE, "; ".join(diagnosis.problems), harness)
        return
    for conflict in plan.conflicts:
        if conflict.harness != harness:
            continue
        kind = MISSING_CONTENT if conflict.kind in (ip.INVENTORY, ip.NO_REVISION) else OWNERSHIP_CONFLICT
        outcome.issue(kind, f"{conflict.path or '-'}: {conflict.detail}", harness)
    for action in plan.changes:
        if action.harness != harness:
            continue
        kind = {ip.CREATE_LINK: NEW_LINK, ip.REMOVE_LINK: REMOVED_LINK}.get(action.kind, DRIFT)
        outcome.issue(kind, f"{action.kind}: {action.path}", harness)


def _content_problem(paths: Paths, manifest: Manifest, sha: str) -> str | None:
    """Why the retained version `sha` cannot serve as content, or None when it verifies."""
    import install_versions as iv

    try:
        iv.retained_version(paths, manifest, sha)
    except iv.VersionError as error:
        return str(error)
    return None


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


def _plan(paths: Paths, manifest: Manifest, request: ip.Request, found: im.Recognition | None = None) -> ip.Plan:
    try:
        if found is None:
            return ip.plan(paths, manifest, request)
        return ip.plan(paths, manifest, request, recognizers=(found.recognizer,),
                       directory_recognizers=(found.directory_recognizer,), stale_links=found.stale_links)
    except ValueError as error:
        raise _Stop(EXIT_USAGE, str(error)) from None


# ---------------------------------------------------------------- legacy migration


def _dotfiles(args: argparse.Namespace) -> Path | None:
    value = getattr(args, "dotfiles_root", None)
    return Path(os.path.abspath(value)) if value else None


def _legacy_plan(paths: Paths, manifest: Manifest, request: ip.Request,
                 dotfiles: Path | None) -> tuple[ip.Plan, im.Recognition | None]:
    """Plan `request`, adopting what legacy recognition under `dotfiles` proves.

    A blocked recognition returns the plan without legacy evidence; the
    caller must stop before applying anything.
    """
    base = _plan(paths, manifest, request)
    if dotfiles is None:
        return base, None
    selected = [h for h, record in base.harness_records.items() if record is not None]
    found = _recognize(paths, manifest, selected, dotfiles, base.current_after)
    assert found is not None
    if found.blocked:
        return base, found
    return _plan(paths, manifest, request, found), found


def _recognize(paths: Paths, manifest: Manifest, selected: Sequence[str], dotfiles: Path | None,
               revision: str | None) -> im.Recognition | None:
    if dotfiles is None:
        return None
    try:
        return im.recognize(paths.home, dotfiles, selected=selected, manifest=manifest,
                            membership=_membership(paths, manifest, selected, revision))
    except im.MigrationError as error:
        raise _Stop(EXIT_USAGE, str(error)) from None


def _membership(paths: Paths, manifest: Manifest, harnesses: Sequence[str],
                revision: str | None) -> dict[str, set[Path]]:
    """Each harness's desired destinations; a harness whose source has no inventory has none, so nothing is stale."""
    members = {}
    for harness in harnesses:
        record = manifest.harnesses.get(harness)
        if record is not None and record.mode == "development" and record.source:
            root = Path(record.source)
        elif revision is not None:
            root = paths.version(revision)
        else:
            continue
        try:
            layout = describe(harness, suite_root=root, active_root=paths.active_link(harness), home=paths.home)
        except InventoryError:
            continue
        members[harness] = {entry.destination for entry in layout.entries}
    return members


def _report_migration(outcome: Outcome, found: im.Recognition) -> None:
    """Record what legacy recognition found: blockers, dangling links left alone, and settings to migrate."""
    outcome.migration = {
        "dotfiles": str(found.dotfiles),
        "blocked": found.blocked,
        "blockers": [b.to_json() for b in found.blockers],
        "states": {h: r.state for h, r in found.harnesses.items() if r.selected},
        "unselected_dangling": [{"harness": l.harness, "path": str(l.destination)}
                                for l in found.unselected_dangling],
        "settings": None if found.settings is None else found.settings.to_json(),
        "settings_backup": None,
    }
    for link in found.unselected_dangling:
        outcome.issue(LEGACY_DANGLING, f"{link.destination}: dangling legacy link of {link.harness}, which "
                                       "is not selected; left unchanged", link.harness)


def _block(outcome: Outcome, plan: ip.Plan, found: im.Recognition, *, written: bool) -> None:
    outcome.harnesses = list(plan.harnesses)
    outcome.revision.update({"current_before": plan.current_before, "current_after": plan.current_after})
    outcome.actions = []
    outcome.conflicts = [b.to_json() for b in found.blockers]
    suffix = "; nothing was written" if written else ""
    outcome.fail(EXIT_DRIFT, f"legacy migration is blocked by {len(found.blockers)} findings in the selected "
                             f"harnesses; no harness was changed{suffix}")


def _migration_text(migration: dict[str, Any] | None) -> list[str]:
    if migration is None:
        return []
    lines = []
    for blocker in migration["blockers"]:
        lines.append(f"to resolve {blocker['path']}: {blocker['instructions']}")
    settings = migration["settings"]
    if settings is not None and not migration["blocked"] and migration["settings_backup"] is None:
        lines.append(f"migrate-settings claude {settings['destination']} (a private local copy of "
                     f"{settings['package']}, which is then removed after a private backup)")
    return lines


def _new_versions(manifest: Manifest, version: MaterializedVersion) -> dict[str, VersionRecord]:
    try:
        recorded = install_state.record_provenance(manifest, version.sha, version.provenance, version.digest)
    except ValueError as error:
        raise _Stop(EXIT_USAGE, str(error)) from None
    return {} if recorded is manifest else {version.sha: recorded.versions[version.sha]}


def _current_revision(paths: Paths) -> str | None:
    return _linked_version(paths, paths.current)


def _linked_version(paths: Paths, link: Path) -> str | None:
    """The version a storage link such as `current` or `cli` names literally, if any."""
    try:
        text = os.readlink(link)
    except OSError:
        return None
    target = Path(text)
    if target.parent == paths.versions and len(target.name) == 40:
        return target.name
    return None


if __name__ == "__main__":
    sys.exit(main())
