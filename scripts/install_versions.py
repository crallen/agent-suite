"""The revision store: retrieve suite revisions from Git, verify them and materialize them.

    store = RevisionStore(paths, repository)        # rejects any repository but the approved one
    upstream = store.refresh()                       # fetch the default branch once
    version = store.retrieve("v1.2", upstream=upstream, expected=pinned_sha)
    manifest = record_provenance(manifest, version.sha, version.provenance)

    version = store.export_local(checkout)           # a local export, `local` provenance
    version = store.retained(manifest, sha)          # offline: a retained version as recorded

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

Standard library only, Python 3.12+.
"""

from __future__ import annotations

import dataclasses
import hashlib
import os
import re
import secrets
import subprocess
from pathlib import Path
from typing import Literal

import install_bootstrap as ib
import install_cli
from install_state import Manifest, Paths, VersionRecord

APPROVED_REPOSITORY = "https://github.com/crallen/agent-suite.git"

Provenance = Literal["upstream", "local"]

_SHA = re.compile(r"[0-9a-f]{40}")
_UPSTREAM_REF = "refs/agent-suite/upstream"
_REQUESTED_REF = "refs/agent-suite/requested"
_GIT_ENVIRONMENT = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_CEILING_DIRECTORIES",
                    "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT")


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
        """A retained version on its recorded provenance, without network access."""
        if not _SHA.fullmatch(sha):
            raise VersionError(f"revision {sha!r} is not a full commit ID")
        record = manifest.versions.get(sha)
        if record is None:
            raise RevisionUnavailable(f"version {sha} is not retained")
        path = self.paths.version(sha)
        if path.is_symlink() or not path.is_dir():
            raise RevisionUnavailable(f"version {sha} is recorded but {path} is missing")
        return Version(sha, record.provenance, path, ib.tree_digest(path))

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
        """The cache repository, rebuilt when it is missing, shallow or not a bare repository."""
        cache = self.cache
        if _is_usable_cache(cache):
            return cache
        if os.path.lexists(cache):
            if cache.is_symlink() or not cache.is_dir():
                os.unlink(cache)
            else:
                ib.remove_tree(cache)
        cache.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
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


def record_provenance(manifest: Manifest, sha: str, provenance: Provenance) -> Manifest:
    """`manifest` with `sha` recorded at `provenance`; `upstream` is never downgraded to `local`."""
    if provenance not in ("upstream", "local"):
        raise ValueError(f"unknown provenance {provenance!r}")
    recorded = manifest.versions.get(sha)
    if recorded is not None and (recorded.provenance == "upstream" or provenance == "local"):
        return manifest
    return dataclasses.replace(manifest, versions={**manifest.versions, sha: VersionRecord(provenance)})


def _is_usable_cache(cache: Path) -> bool:
    if cache.is_symlink() or not cache.is_dir():
        return False
    result = _git(cache, "rev-parse", "--is-bare-repository", "--is-shallow-repository")
    return result.returncode == 0 and result.stdout.split() == [b"true", b"false"]


def _git(git_dir: Path | None, *args: str) -> subprocess.CompletedProcess:
    """Run Git against `git_dir` exactly, never a repository found by searching upward."""
    environ = {k: v for k, v in os.environ.items() if k not in _GIT_ENVIRONMENT}
    environ["GIT_TERMINAL_PROMPT"] = "0"
    prefix = ["git"] if git_dir is None else ["git", f"--git-dir={git_dir}"]
    return subprocess.run([*prefix, *args], capture_output=True, env=environ, check=False)


def _detail(result: subprocess.CompletedProcess) -> str:
    return result.stderr.decode(errors="replace").strip() or f"exit {result.returncode}"
