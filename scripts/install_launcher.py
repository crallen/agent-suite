"""Decide which installed installer runs an operation, and hand work to it.

    installer = choose_installer(paths, target=version_root, running_meta=own_meta)
    code = run_installer(paths.version(sha), ["update", "--json"], environ, handoff=sha)
    problems = promote_cli(paths, sha)                # after the handed-off transaction succeeded
    code = dispatch_recovery(paths, running_writer, environ)

Every decision here reads a version's static files, never its code:
`install-meta.json` for the state schema range an installer supports, and the
exported tree for the digest check. Only `run_installer` executes another
version's installer, in a fresh interpreter, and only after the caller has
verified that exact version.

State compatibility. The pin or an update selects content independently of
the CLI revision. `choose_installer` prefers the target version's installer
when it supports the recorded state schema; otherwise the running, installed
CLI activates only the target's verified content; when neither supports it,
the operation stops with exit 2 before anything changes.

Handoff. The running CLI resolves and verifies a version, records what it
established, and runs that exact version's `scripts/install.py` with
`AGENT_SUITE_BOOTSTRAP_REVISION` naming the version's own SHA, which tells it
to activate itself instead of resolving anything again.

CLI promotion. The `cli` link and the launcher keep selecting the previous
installer until the handed-off transaction has verified and committed.
`promote_cli` then checks that the new installer reads the committed state
and that every retained rollback target still verifies, and only then points
`cli` and the launcher at it; otherwise the previous CLI stays. State
records the handed-over version as `promotion` from before the hand-off
until the promotion settles (`settle_promotion`): it keeps the version from
pruning, and it is the only version a later update promotes, so a CLI left on
a newer installer after a rollback is never demoted.

Journal dispatch. A transaction journal names the installer revision that
wrote it and a digest of that version's exported tree. Before a mutating
command runs, `dispatch_recovery` sends recovery to that exact writer when it
is not the running installer, after checking the digest. A writer that is
missing or no longer matches leaves the journal in place and exits 4.

Standard library only, Python 3.12+.
"""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Literal

import install_bootstrap as ib
import install_plan as ip
import install_state
import install_transaction as it
import install_versions as iv
from install_state import Manifest, Paths

EXIT_USAGE = 2
EXIT_MANUAL = 4

TARGET = "target"    # the target version's own installer runs the operation
RUNNING = "running"  # the running CLI activates the target's content

# Commands that mutate, and so must not start while another installer's journal is pending.
MUTATING = frozenset({"install", "repair", "uninstall", "update", "rollback", "prune", "recover"})
MUTATING_DEV = frozenset({"enable", "disable"})


class DispatchError(ib.BootstrapError):
    """No installer can safely run the operation; nothing was changed."""


@dataclasses.dataclass(frozen=True)
class Choice:
    installer: Literal["target", "running"]
    schema: int | None  # the recorded state schema, None without state
    reason: str


def own_meta() -> ib.InstallMeta:
    """The state schema range of the installer this code belongs to."""
    return ib.read_install_meta(Path(__file__).resolve().parent.parent)


def choose_installer(paths: Paths, target: Path, running_meta: ib.InstallMeta) -> Choice:
    """Which installer performs an operation that activates the version at `target`.

    Reads the target's `install-meta.json` without importing its code. A
    target without a readable range is treated as not supporting the state.
    """
    schema = ib.recorded_state_schema(paths)
    if schema is not None and running_meta.supports(schema) and schema < running_meta.max_state_schema:
        # The running installer migrates older state when it opens its first session, before any hand-off.
        schema = running_meta.max_state_schema
    try:
        target_meta: ib.InstallMeta | None = ib.read_install_meta(target)
    except ib.BootstrapError:
        target_meta = None
    if target_meta is not None and (schema is None or target_meta.supports(schema)):
        return Choice(TARGET, schema, f"the installer of {target.name} supports the recorded state")
    if schema is None or running_meta.supports(schema):
        return Choice(RUNNING, schema, f"the installer of {target.name} does not support state schema "
                                       f"{schema}; the installed CLI activates its content")
    detail = (f"{target_meta.min_state_schema}-{target_meta.max_state_schema}" if target_meta
              else "no readable install-meta.json")
    raise DispatchError(
        f"state schema {schema} is supported neither by the installer of {target.name} ({detail}) nor by "
        f"the installed CLI ({running_meta.min_state_schema}-{running_meta.max_state_schema}); "
        "nothing was changed", EXIT_USAGE)


def run_installer(root: Path, argv: Sequence[str], environ: Mapping[str, str], *,
                  handoff: str | None = None) -> int:
    """Run the installer of the version at `root`; see `install_bootstrap.run_version`."""
    return ib.run_version(root, argv, environ, handoff=handoff)


# ---------------------------------------------------------------- CLI promotion


def promotion_problems(paths: Paths, manifest: Manifest, sha: str, *, keep: int) -> list[str]:
    """Why the installer of version `sha` must not become the CLI yet; empty when it may.

    It must read the committed state, and every retained rollback target
    must still verify and plan without inventory or revision conflicts, so
    the new CLI can roll back to any of them offline. The plan is the
    running installer's, over each target's static content: a candidate's
    code is never imported. Ownership conflicts are the home directory's,
    not the target's, and do not block promotion.
    """
    problems = []
    schema = ib.recorded_state_schema(paths)
    try:
        meta = ib.read_install_meta(paths.version(sha))
        if schema is not None and not meta.supports(schema):
            problems.append(f"the installer of {sha} does not support state schema {schema}")
    except ib.BootstrapError as error:
        problems.append(str(error))
    for target in install_state.retained_activations(manifest, keep):
        if target == sha:
            continue
        try:
            iv.retained_version(paths, manifest, target)
        except iv.VersionError as error:
            problems.append(f"rollback target {target} does not verify: {error}")
            continue
        # Content the planner cannot turn into an activation could never be rolled back to.
        plan = iv.plan_activation(paths, manifest, target)
        unsupported = [c for c in plan.conflicts if c.kind in (ip.INVENTORY, ip.NO_REVISION)]
        if unsupported:
            detail = "; ".join(f"{c.harness}: {c.detail}" for c in unsupported)
            problems.append(f"rollback target {target} cannot be activated: {detail}")
    return problems


def promote_cli(paths: Paths, manifest: Manifest, sha: str, *, keep: int) -> list[str]:
    """Point `cli` and the launcher at version `sha` once it verifies; return why it did not."""
    problems = promotion_problems(paths, manifest, sha, keep=keep)
    if problems:
        return problems
    version = paths.version(sha)
    launcher = version / ib.LAUNCHER_SOURCE
    try:
        points = ib.inspect_entry_points(paths, sha, launcher.read_bytes())
    except (ib.BootstrapError, OSError) as error:
        return [str(error)]
    if points.create_cli or points.replace_cli:
        ib.point_cli(paths, sha)
    if points.create_launcher or points.replace_launcher:
        ib.place_launcher(paths, launcher)
    return []


def settle_promotion(paths: Paths, writer: it.Writer, sha: str) -> None:
    """Drop the pending promotion of `sha` from state, once it was promoted or can no longer be.

    Best effort: if the lock or state cannot be used now, or a journal is
    pending, which only a mutating command recovers, the marker stays, and
    the next update settles it.
    """
    if os.path.lexists(paths.journal):
        return
    try:
        with it.session(paths, writer) as tx:
            if tx.manifest.promotion == sha:
                tx.record(dataclasses.replace(tx.manifest, promotion=None))
    except (install_state.StateError, install_state.LockHeldError, it.TransactionError, OSError):
        pass


# ---------------------------------------------------------------- journal dispatch


def is_mutating(argv: Sequence[str]) -> bool:
    """Whether `argv` asks for a real mutation, which must not start before pending recovery."""
    if not argv or "--dry-run" in argv or "-h" in argv or "--help" in argv:
        return False
    if argv[0] == "dev":
        return len(argv) > 1 and argv[1] in MUTATING_DEV
    return argv[0] in MUTATING


def journal_writer(paths: Paths) -> it.Writer | None:
    """The writer a pending journal names in its header, or None when there is none to dispatch on.

    Only the stable header is read, so a journal of another format still
    names its writer; anything unreadable is left to the running installer,
    which reports it and preserves the journal.
    """
    try:
        data = json.loads(paths.journal.read_bytes())
        writer = data["writer"]
        return it.Writer(writer["revision"], writer["tree_digest"])
    except (OSError, ValueError, TypeError, KeyError):
        return None


def verified_writer(paths: Paths, writer: it.Writer) -> Path:
    """The retained version directory of `writer`, checked against its journaled and recorded tree digests.

    The writer must be a version the manifest records, with the digest the
    journal names, and its directory must still hash to it. A schema 1
    manifest recorded no digest, so there the journaled one alone decides.
    """
    try:
        manifest = install_state.read_manifest(paths)
    except install_state.StateError as error:
        raise DispatchError(f"{error}; the journal is preserved at {paths.journal}", EXIT_MANUAL) from None
    record = manifest.versions.get(writer.revision) if manifest is not None else None
    if record is None:
        raise DispatchError(f"the unfinished transaction names installer {writer.revision}, which is not a version "
                            f"the manifest records; nothing was run and the journal is preserved at "
                            f"{paths.journal}", EXIT_MANUAL)
    if record.digest is not None and record.digest != writer.tree_digest:
        raise DispatchError(f"the unfinished transaction names installer {writer.revision} with digest "
                            f"{writer.tree_digest}, but its recorded digest is {record.digest}; nothing was run "
                            f"and the journal is preserved at {paths.journal}", EXIT_MANUAL)
    root = paths.version(writer.revision)
    if root.is_symlink() or not root.is_dir():
        raise DispatchError(f"the unfinished transaction was written by installer {writer.revision}, which is "
                            f"no longer at {root}; the journal is preserved at {paths.journal}", EXIT_MANUAL)
    digest = ib.tree_digest(root)
    if digest != writer.tree_digest:
        raise DispatchError(f"the unfinished transaction was written by installer {writer.revision}, but {root} "
                            f"no longer matches its digest ({digest}, journaled {writer.tree_digest}); "
                            f"the journal is preserved at {paths.journal}", EXIT_MANUAL)
    return root


def dispatch_recovery(paths: Paths, running: it.Writer, environ: Mapping[str, str], *,
                      argv: Sequence[str] = (), runner=run_installer) -> int | None:
    """Send a pending transaction written by another installer to that writer for recovery.

    Returns None when nothing was dispatched (no journal, an unreadable one,
    or one this installer wrote itself), otherwise the writer's exit code;
    only 0 lets the caller go on. The `--lock-file` of the command in `argv`
    goes with it, so the writer may restore that pin file. Raises
    DispatchError (exit 4) when the writer is missing or does not verify.
    """
    writer = journal_writer(paths)
    if writer is None or writer == running:
        return None
    root = verified_writer(paths, writer)
    lock = lock_file_argument(argv)
    print(f"agent-suite: recovering the unfinished transaction with its writer {writer.revision}",
          file=sys.stderr)
    code = runner(root, ["recover", *(["--lock-file", os.path.abspath(lock)] if lock else [])], environ)
    if code == EXIT_USAGE:
        raise DispatchError(f"installer {writer.revision} could not run recover (exit {code}); it may predate "
                            f"that command. The journal is preserved at {paths.journal}; let that installer "
                            f"recover it with `python3 {root / ib.ENTRY_SCRIPT} repair`",
                            EXIT_MANUAL)
    return code


def lock_file_argument(argv: Sequence[str]) -> str | None:
    """The value of `--lock-file` in a command line, or None."""
    for index, item in enumerate(argv):
        if item == "--lock-file" and index + 1 < len(argv):
            return argv[index + 1]
        if item.startswith("--lock-file="):
            return item.partition("=")[2]
    return None
