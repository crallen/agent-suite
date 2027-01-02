"""The revision store: retrieve suite revisions from Git, verify them and materialize them.

    store = RevisionStore(paths, repository)        # rejects any repository but the approved one
    upstream = store.refresh()                       # fetch the default branch once
    version = store.retrieve("v1.2", upstream=upstream, expected=pinned_sha)
    manifest = record_provenance(manifest, version.sha, version.provenance, version.digest)

    version = store.export_local(checkout)           # a local export, `local` provenance
    version = store.retained(manifest, sha)          # offline: a retained version, digest verified

Stable transitions run inside an `install_transaction.session`:

    with install_transaction.session(paths, writer) as tx:
        activate(tx, version)                        # switch `current`, reconcile every stable harness
        rollback(tx)                                 # offline, to the previous successful activation
        rollback(tx, sha)                            # offline, to a specific retained version
        prune(tx)                                    # remove verified inactive versions
    survey(paths, manifest)                          # read-only: what prune would keep and remove

`retrieve` resolves a branch or tag to an exact commit, fetches it into the
disposable Git cache under `$XDG_CACHE_HOME/agent-suite`, checks that the
commit is the one requested, and accepts it only when it is an ancestor of the
freshly fetched upstream default branch. Only then is it materialized into
`versions/<sha>` (through `install_bootstrap.materialize`, which exports from
Git objects, verifies every blob, seals the tree and renames it into place),
and it comes back with `upstream` provenance. Retrieving a revision that is
already retained reuses its version directory when the digest still matches,
and upgrades a `local` version once `record_provenance` records the result.

The store writes no state. Recording provenance is the caller's transaction.
History is always retained: fetches are full, never `--depth`, so a commit
missing after the default branch is fetched is not on that branch.

`activate` plans the switch of `current` with `install_plan`, which expands
it to every installed stable harness, and applies it as one journaled
transaction: the `current` link is replaced atomically, each harness's
membership is reconciled in both directions, and the commit appends the
activation to the manifest history. Development overrides are never planned
by a switch. Rollback is an activation of a retained version found offline.

Retention keeps `current` and the `KEEP_PREVIOUS` most recent other
revisions in the activation history. `prune` removes only recorded versions
that are outside retention, protected by nothing, and still match their
recorded digest; it never runs as part of an activation. Unrecorded version
directories are left alone, since a bootstrap materializes a version before
it takes the operation lock to record it.

Standard library only, Python 3.12+.
"""

from __future__ import annotations

import dataclasses
import datetime
import hashlib
import os
import re
import secrets
import subprocess
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Literal

import install_bootstrap as ib
import install_cli
import install_git
import install_lock
import install_plan as ip
import install_state
import install_transaction as it
from install_state import Manifest, Paths, record_provenance

__all__ = ["record_provenance"]  # re-exported: provenance recording lives with the manifest

APPROVED_REPOSITORY = "https://github.com/crallen/agent-suite.git"

Provenance = Literal["upstream", "local"]

_SHA = re.compile(r"[0-9a-f]{40}")
_UPSTREAM_REF = "refs/agent-suite/upstream"
_REQUESTED_REF = "refs/agent-suite/requested"
# The only configuration a cache repository may hold: what `git init --bare` writes.
_CACHE_CONFIG = frozenset({"core.repositoryformatversion", "core.filemode", "core.bare", "core.ignorecase",
                           "core.precomposeunicode", "core.logallrefupdates"})
# Files that would make the cache read objects or history from somewhere else.
_CACHE_REDIRECTS = ("objects/info/alternates", "objects/info/http-alternates", "info/grafts", "shallow",
                    "commondir", "config.worktree")


class VersionError(ib.BootstrapError):
    """A revision cannot be retrieved or trusted; nothing was materialized."""


class RevisionUnavailable(VersionError):
    """The repository or the requested revision could not be reached or does not exist."""

    def __init__(self, message: str) -> None:
        super().__init__(message, install_cli.EXIT_DRIFT)


class RevisionRejected(VersionError):
    """The revision was fetched but is not the one requested or not on the upstream default branch."""

    def __init__(self, message: str) -> None:
        super().__init__(message, install_cli.EXIT_DRIFT)


@dataclasses.dataclass(frozen=True)
class Version:
    """A materialized version and the trust its retrieval established."""

    sha: str
    provenance: Provenance
    path: Path
    digest: str  # install_bootstrap's tree digest, "sha256:<hex>"


@dataclasses.dataclass(frozen=True)
class Upstream:
    """The upstream default branch as one fetch found it."""

    repository: str
    sha: str


class RevisionStore:
    """Retrieval and materialization for one approved repository.

    `approved` exists so tests can point the store at a local repository;
    installation code leaves it at `APPROVED_REPOSITORY`.
    """

    def __init__(self, paths: Paths, repository: str = APPROVED_REPOSITORY, *,
                 approved: str = APPROVED_REPOSITORY) -> None:
        if repository != approved:
            raise VersionError(f"repository {repository!r} is not the approved suite repository {approved!r}")
        self.paths = paths
        self.repository = repository

    @property
    def cache(self) -> Path:
        """The bare Git repository caching this repository's objects; disposable."""
        key = hashlib.sha256(self.repository.encode()).hexdigest()[:16]
        return self.paths.cache / "repositories" / f"{key}.git"

    # ------------------------------------------------------------ network

    def refresh(self) -> Upstream:
        """Fetch the upstream default branch, with full history, and return its tip."""
        cache = self._open_cache()
        self._fetch(cache, f"+HEAD:{_UPSTREAM_REF}", what="the default branch")
        return Upstream(self.repository, self._peel(cache, _UPSTREAM_REF))

    def retrieve(self, revision: str, *, expected: str | None = None,
                 upstream: Upstream | None = None) -> Version:
        """Fetch, verify and materialize `revision`, a full commit ID, branch or tag.

        `expected` is the commit the caller requires, such as a pin; a
        revision resolving anywhere else is rejected. `upstream` reuses an
        earlier `refresh` so one operation resolves the default branch once.
        """
        if expected is not None and not _SHA.fullmatch(expected):
            raise VersionError(f"expected revision {expected!r} is not a full commit ID")
        if upstream is None:
            upstream = self.refresh()
        elif upstream.repository != self.repository:
            raise VersionError(f"the default branch was fetched from {upstream.repository}, not {self.repository}")
        cache = self._open_cache()
        sha = self._resolve(cache, revision)
        if expected is not None and sha != expected:
            raise RevisionRejected(f"{revision} resolves to {sha}, not the expected {expected}")
        if not self._is_ancestor(cache, sha, upstream.sha):
            raise RevisionRejected(
                f"commit {sha} is not on the default branch of {self.repository} (at {upstream.sha}); "
                "a fork-only or unreachable commit is never installed")
        digest = ib.materialize(self.paths, cache, sha)
        return Version(sha, "upstream", self.paths.version(sha), digest)

    # ------------------------------------------------------------ local and offline

    def export_local(self, checkout: Path, revision: str | None = None) -> Version:
        """Materialize a commit of a local checkout; the owner's own trust decision, no ancestry check."""
        sha = ib.resolve_commit(checkout, revision)
        digest = ib.materialize(self.paths, checkout, sha)
        return Version(sha, "local", self.paths.version(sha), digest)

    def retained(self, manifest: Manifest, sha: str) -> Version:
        """A retained version on its recorded provenance and digest, without network access."""
        return retained_version(self.paths, manifest, sha)

    # ------------------------------------------------------------ Git

    def _resolve(self, cache: Path, revision: str) -> str:
        """The exact commit `revision` names upstream, fetched into the cache."""
        if _SHA.fullmatch(revision):
            if not self._has_commit(cache, revision):
                self._fetch(cache, revision, what=f"commit {revision}")
            sha = self._peel(cache, revision)
            if sha != revision:
                raise RevisionRejected(f"{revision} names an object whose commit is {sha}; "
                                       "give the commit ID itself")
            return sha
        ref = self._remote_ref(revision)
        self._fetch(cache, f"+{ref}:{_REQUESTED_REF}", what=ref)
        return self._peel(cache, _REQUESTED_REF)

    def _remote_ref(self, name: str) -> str:
        """The one branch or tag upstream named `name`."""
        if name.startswith("-") or _git(None, "check-ref-format", f"refs/heads/{name}").returncode != 0:
            raise VersionError(f"revision {name!r} is neither a full commit ID nor a branch or tag name")
        candidates = (f"refs/heads/{name}", f"refs/tags/{name}")
        listing = _git(None, "ls-remote", "--end-of-options", self.repository, *candidates)
        if listing.returncode != 0:
            raise RevisionUnavailable(f"cannot list {self.repository}: {_detail(listing)}")
        found = {line.split("\t", 1)[1] for line in listing.stdout.decode().splitlines() if "\t" in line}
        matches = [ref for ref in candidates if ref in found]
        if not matches:
            raise RevisionUnavailable(f"{self.repository} has no branch or tag named {name}")
        if len(matches) > 1:
            raise VersionError(f"{name} names both a branch and a tag in {self.repository}; "
                               "give the full ref or a commit ID")
        return matches[0]

    def _fetch(self, cache: Path, refspec: str, *, what: str) -> None:
        result = _git(cache, "-c", "fetch.fsckObjects=true", "fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
                      "--end-of-options", self.repository, refspec)
        if result.returncode != 0:
            raise RevisionUnavailable(f"cannot fetch {what} from {self.repository}: {_detail(result)}")

    def _peel(self, cache: Path, name: str) -> str:
        result = _git(cache, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{name}^{{commit}}")
        sha = result.stdout.decode().strip()
        if result.returncode != 0 or not _SHA.fullmatch(sha):
            raise RevisionUnavailable(f"{name} does not name a commit in {self.repository}")
        return sha

    def _has_commit(self, cache: Path, sha: str) -> bool:
        result = _git(cache, "cat-file", "-t", sha)
        return result.returncode == 0 and result.stdout.strip() == b"commit"

    def _is_ancestor(self, cache: Path, sha: str, tip: str) -> bool:
        result = _git(cache, "merge-base", "--is-ancestor", sha, tip)
        if result.returncode not in (0, 1):
            raise VersionError(f"cannot check the ancestry of {sha}: {_detail(result)}")
        return result.returncode == 0

    def _open_cache(self) -> Path:
        """The cache repository, rebuilt unless it is a plain bare repository only the installer configured.

        Git ignores replace refs, grafts and commit graphs under the
        installer's policy (`install_git`); configuration or alternates
        planted here could still redirect a fetch, so such a cache is
        discarded and fetched again.
        """
        cache = self.cache
        if _is_usable_cache(cache):
            return cache
        ib._make_directories(self.paths, cache.parent, 0o700)
        if os.path.lexists(cache):
            if cache.is_symlink() or not cache.is_dir():
                os.unlink(cache)
            else:
                ib.remove_tree(cache)
        staging = cache.parent / f".staging-{cache.name}-{secrets.token_hex(8)}"
        try:
            created = _git(None, "init", "--quiet", "--bare", str(staging))
            if created.returncode != 0:
                raise VersionError(f"cannot create the Git cache at {cache}: {_detail(created)}")
            try:
                os.rename(staging, cache)
            except OSError:
                if not _is_usable_cache(cache):
                    raise
        finally:
            if os.path.lexists(staging):
                ib.remove_tree(staging)
        return cache


def retained_version(paths: Paths, manifest: Manifest, sha: str) -> Version:
    """A retained version, verified offline against the digest recorded when it was materialized."""
    if not _SHA.fullmatch(sha):
        raise VersionError(f"revision {sha!r} is not a full commit ID")
    record = manifest.versions.get(sha)
    if record is None:
        raise RevisionUnavailable(f"version {sha} is not retained")
    path = paths.version(sha)
    if path.is_symlink() or not path.is_dir():
        raise RevisionUnavailable(f"version {sha} is recorded but {path} is missing")
    digest = ib.tree_digest(path)
    if digest != record.digest:
        raise RevisionRejected(f"{path} no longer matches its recorded digest ({digest}, recorded "
                               f"{record.digest}); it changed after installation and is not activated")
    return Version(sha, record.provenance, path, digest)


# ---------------------------------------------------------------- stable transitions

KEEP_PREVIOUS = 2  # successful stable revisions retained besides `current`


class ActivationBlocked(VersionError):
    """The activation plan has conflicts; nothing was written."""

    def __init__(self, plan: ip.Plan) -> None:
        self.plan = plan
        detail = "; ".join(f"{c.harness} {c.path or '-'}: {c.detail}" for c in plan.conflicts)
        super().__init__(f"activating {plan.current_after} is blocked by {len(plan.conflicts)} conflicts: {detail}",
                         install_cli.EXIT_DRIFT)


class NoRollbackTarget(VersionError):
    """The history holds no successful activation to return to."""

    def __init__(self, message: str) -> None:
        super().__init__(message, install_cli.EXIT_DRIFT)


@dataclasses.dataclass(frozen=True)
class Transition:
    """A committed stable transition: the plan it applied and the manifest it committed."""

    plan: ip.Plan
    manifest: Manifest


def plan_activation(paths: Paths, manifest: Manifest, sha: str, *, install: Sequence[str] = (),
                    recognizers: Sequence[ip.Recognizer] = (),
                    directory_recognizers: Sequence[ip.DirectoryRecognizer] = ()) -> ip.Plan:
    """Plan making `sha` the stable version, reconciling every installed stable harness. Never mutates.

    `install` adds harnesses to install at the same time; a dry run reports this plan.
    """
    return ip.plan(paths, manifest, ip.Request(install=tuple(install), revision=sha),
                   recognizers, directory_recognizers)


def activate(tx: it.Session, version: Version, *, install: Sequence[str] = (),
             recognizers: Sequence[ip.Recognizer] = (),
             directory_recognizers: Sequence[ip.DirectoryRecognizer] = (),
             verifiers: Sequence[it.Verifier] = (), now: datetime.datetime | None = None,
             pin: install_lock.PinRecord | None = None) -> Transition:
    """Make `version` the stable version in one journaled transaction.

    The version directory must still match `version.digest`. Its provenance
    and digest are recorded with the commit, and a change of `current` is
    appended to the history. `pin`, from `install_lock.plan_change`, is
    written after verification under the same journal, so a failed pin
    write rolls the activation back. Raises `ActivationBlocked` before writing
    anything, and the transaction's `TransactionAborted` or `RecoveryError`
    when applying fails.
    """
    path = tx.paths.version(version.sha)
    if path.is_symlink() or not path.is_dir():
        raise RevisionUnavailable(f"version {version.sha} is not materialized at {path}")
    digest = ib.tree_digest(path)
    if digest != version.digest:
        raise RevisionRejected(f"{path} does not match the verified digest {version.digest} (found {digest})")
    try:
        recorded = record_provenance(tx.manifest, version.sha, version.provenance, version.digest)
    except ValueError as error:
        raise RevisionRejected(str(error)) from None
    plan = plan_activation(tx.paths, tx.manifest, version.sha, install=install, recognizers=recognizers,
                           directory_recognizers=directory_recognizers)
    if plan.blocked:
        raise ActivationBlocked(plan)
    committed = tx.apply(plan, new_versions={version.sha: recorded.versions[version.sha]},
                         verifiers=verifiers, now=now, pin=pin)
    return Transition(plan, committed)


def rollback_target(manifest: Manifest, revision: str | None = None) -> str:
    """The revision a rollback activates: `revision`, or the previous successful activation."""
    if revision is None:
        previous = install_state.previous_activation(manifest)
        if previous is None:
            raise NoRollbackTarget("no previous successful stable activation is recorded; "
                                   "name a retained version with its full commit ID")
        return previous
    if not _SHA.fullmatch(revision):
        raise VersionError(f"rollback needs the full commit ID of a retained version, got {revision!r}")
    return revision


def rollback(tx: it.Session, revision: str | None = None, *, verifiers: Sequence[it.Verifier] = (),
             now: datetime.datetime | None = None) -> Transition:
    """Activate a retained version offline: the previous successful activation, or `revision`.

    Membership is reconciled in both directions, development overrides are
    left alone, and the rollback is itself recorded as an activation.
    """
    sha = rollback_target(tx.manifest, revision)
    version = retained_version(tx.paths, tx.manifest, sha)
    return activate(tx, version, verifiers=verifiers, now=now)


# ---------------------------------------------------------------- retention and pruning

KEEP = "keep"      # retained or protected
REMOVE = "remove"  # a verified inactive version prune deletes
FORGET = "forget"  # recorded, but its directory is gone: prune drops the record
SKIP = "skip"      # not provably the suite's unused version; left in place

_PRUNING = ".pruning-"


@dataclasses.dataclass(frozen=True)
class VersionStatus:
    sha: str
    recorded: bool
    action: str
    reasons: tuple[str, ...]  # why it is kept or skipped

    def to_json(self) -> dict[str, object]:
        return {"revision": self.sha, "recorded": self.recorded, "action": self.action, "reasons": list(self.reasons)}


@dataclasses.dataclass(frozen=True)
class Survey:
    """Every version the store holds or the manifest records, and what pruning does with it."""

    versions: tuple[VersionStatus, ...]

    def of(self, action: str) -> tuple[str, ...]:
        return tuple(v.sha for v in self.versions if v.action == action)

    def to_json(self) -> list[dict[str, object]]:
        return [v.to_json() for v in self.versions]


def survey(paths: Paths, manifest: Manifest, *, keep: int = KEEP_PREVIOUS,
           writers: Iterable[str] = (), pinned: str | None = None) -> Survey:
    """What `prune` would keep, remove, forget and skip. Reads only; needs no lock or network.

    `writers` names installer revisions that must survive, such as the one
    running; the writer of an unfinished journal is always protected, and so
    is `pinned`, the revision a given pin file names.
    """
    if keep < 0:
        raise ValueError("keep must not be negative")
    protected: dict[str, list[str]] = {}

    def protect(sha: str | None, reason: str) -> None:
        if sha is not None and _SHA.fullmatch(sha):
            protected.setdefault(sha, []).append(reason)

    retained = install_state.retained_activations(manifest, keep)
    protect(manifest.current, "current")
    for sha in retained[1 if manifest.current is not None else 0:]:
        protect(sha, "recent activation")
    protect(_version_named(paths, paths.current), "current link")
    protect(_version_named(paths, paths.cli), "cli")
    protect(pinned, "pinned")
    protect(manifest.promotion, "pending CLI promotion")
    for writer in writers:
        protect(writer, "running installer")
    pending = it.pending_recovery(paths)
    unreadable_journal = pending is not None and pending.writer is None
    if pending is not None and pending.writer is not None:
        protect(pending.writer.revision, "journal writer")
    for entry in manifest.entries:
        if entry.source.kind == "revision":
            protect(entry.source.value, "managed entry source")
    for harness in install_state.HARNESSES:
        protect(_version_named(paths, paths.active_link(harness)), f"{harness} activation")
        record = manifest.harnesses.get(harness)
        if record is not None and record.source is not None:
            protect(_version_named(paths, Path(record.source)), f"{harness} development source")

    present = _stored_versions(paths)
    statuses = []
    for sha in sorted(set(present) | set(manifest.versions)):
        recorded = sha in manifest.versions
        if sha in protected:
            statuses.append(VersionStatus(sha, recorded, KEEP, tuple(protected[sha])))
        elif unreadable_journal:
            statuses.append(VersionStatus(sha, recorded, KEEP, ("an unfinished journal cannot be read",)))
        elif not recorded:
            statuses.append(VersionStatus(sha, False, SKIP, ("not recorded in the manifest; "
                                                             "a bootstrap may be installing it",)))
        elif sha not in present:
            statuses.append(VersionStatus(sha, True, FORGET, ("directory is missing",)))
        elif ib.tree_digest(paths.version(sha)) != manifest.versions[sha].digest:
            statuses.append(VersionStatus(sha, True, SKIP, ("changed since it was recorded",)))
        else:
            statuses.append(VersionStatus(sha, True, REMOVE, ()))
    return Survey(tuple(statuses))


def prune(tx: it.Session, *, keep: int = KEEP_PREVIOUS, pinned: str | None = None) -> Survey:
    """Remove verified inactive versions and drop their records; return the survey it acted on.

    Each directory is first renamed aside within the version store, so a
    concurrent bootstrap sees it whole or not at all, then unsealed and
    removed. The manifest drops the records last: a crash in between leaves a
    recorded but missing version, which the next prune forgets, and a
    renamed-aside directory, which it removes.
    """
    _discard_pruned(tx.paths)
    found = survey(tx.paths, tx.manifest, keep=keep, writers=(tx.writer.revision,), pinned=pinned)
    for sha in found.of(REMOVE):
        aside = tx.paths.versions / f"{_PRUNING}{sha}-{secrets.token_hex(8)}"
        os.rename(tx.paths.version(sha), aside)
        ib.remove_tree(aside)
    gone = set(found.of(REMOVE)) | set(found.of(FORGET))
    if gone:
        versions = {sha: r for sha, r in tx.manifest.versions.items() if sha not in gone}
        tx.record(dataclasses.replace(tx.manifest, versions=versions))
    return found


def _discard_pruned(paths: Paths) -> None:
    """Finish removing directories an interrupted prune renamed aside."""
    if not paths.versions.is_dir():
        return
    for child in paths.versions.iterdir():
        if child.name.startswith(_PRUNING) and not child.is_symlink() and child.is_dir():
            ib.remove_tree(child)


def _stored_versions(paths: Paths) -> list[str]:
    """SHAs with a real version directory; staging and pruning directories are not versions."""
    if not paths.versions.is_dir():
        return []
    return [child.name for child in paths.versions.iterdir()
            if _SHA.fullmatch(child.name) and not child.is_symlink() and child.is_dir()]


def _version_named(paths: Paths, path: Path) -> str | None:
    """The version a link or path resolves into, if any."""
    resolved = Path(os.path.realpath(path))
    if resolved.is_relative_to(paths.versions):
        parts = resolved.relative_to(paths.versions).parts
        if parts and _SHA.fullmatch(parts[0]):
            return parts[0]
    return None


def _is_usable_cache(cache: Path) -> bool:
    if cache.is_symlink() or not cache.is_dir():
        return False
    if any(os.path.lexists(cache / name) for name in _CACHE_REDIRECTS):
        return False
    config = cache / "config"
    if config.is_symlink() or not config.is_file():
        return False
    listing = install_git.run(["config", "--file", str(config), "--no-includes", "--name-only", "--list", "-z"])
    keys = {key.lower() for key in listing.stdout.decode(errors="replace").split("\0") if key}
    if listing.returncode != 0 or not keys <= {key.lower() for key in _CACHE_CONFIG}:
        return False
    result = _git(cache, "rev-parse", "--is-bare-repository", "--is-shallow-repository")
    return result.returncode == 0 and result.stdout.split() == [b"true", b"false"]


def _git(git_dir: Path | None, *args: str) -> subprocess.CompletedProcess:
    """Run Git against `git_dir` exactly, under the installer's Git policy, with network access."""
    return install_git.run(args, git_dir=git_dir, network=True)


def _detail(result: subprocess.CompletedProcess) -> str:
    return result.stderr.decode(errors="replace").strip() or f"exit {result.returncode}"
