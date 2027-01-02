"""The one way the installer runs Git: an environment and settings no repository can redirect.

    result = install_git.run(["rev-parse", "HEAD"], work_tree=checkout)
    result = install_git.run(["fetch", url, refspec], git_dir=cache, network=True)
    keys = install_git.unsafe_config(git_dir)   # keys that would make Git run code or fetch

Every installer module that runs Git goes through `run`, so a hardening
change reaches each call site at once. The policy:

- The environment is built from an allowlist (PATH, HOME, TMPDIR, LANG and
  LC_*), so no inherited GIT_* variable picks the repository, its objects or
  extra configuration. System and global configuration are not read
  (`GIT_CONFIG_NOSYSTEM`, `GIT_CONFIG_GLOBAL=/dev/null`): a user's
  `url.*.insteadOf` cannot redirect the approved repository.
- Replace refs, grafts and the commit graph are ignored, so history reads
  come from the commit objects themselves. A planted `refs/replace`,
  `info/grafts` or commit-graph file cannot make a fork-only commit look
  like an ancestor.
- Hooks, the file system monitor, the untracked cache and the personal
  attributes file are off, and no optional locks are taken.
- Without `network=True` no transport is allowed at all and a partial
  clone never fetches lazily, so a hostile checkout's `core.sshCommand` or
  promisor remote never runs. With it, the `ext` transport stays refused.

Repository configuration the command line cannot override, such as a clean
filter or an include, is what `unsafe_config` reports; callers refuse, or
treat as unverified, a repository that has any.

Standard library only, Python 3.12+.
"""

from __future__ import annotations

import contextlib
import os
import re
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

_INHERITED = ("PATH", "HOME", "TMPDIR", "LANG")

SETTINGS = (
    "-c", "core.useReplaceRefs=false",
    "-c", "core.commitGraph=false",
    "-c", "core.fsmonitor=false",
    "-c", "core.hooksPath=/dev/null",
    "-c", "core.untrackedCache=false",
    "-c", "core.attributesFile=/dev/null",  # a personal attributes file cannot rewrite content
    "-c", "protocol.ext.allow=never",
    "-c", "diff.ignoreSubmodules=all",  # a submodule's own configuration is never read
    "-c", "submodule.recurse=false",
)
_OFFLINE = ("-c", "protocol.allow=never")

# Repository configuration that runs a program or reaches a remote even under SETTINGS.
# The monitor and hooks are not here: the settings above switch them off.
_UNSAFE = re.compile(
    r"(include\..*|includeif\..*"
    r"|core\.(sshcommand|gitproxy|alternaterefscommand)"
    r"|extensions\.partialclone|remote\..*\.(promisor|partialclonefilter)"
    r"|filter\..*|diff\..*\.(textconv|command)|merge\..*\.driver)")


def environment(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """Git's environment: the allowlisted variables of this process and the fixed policy."""
    environ = {k: v for k, v in os.environ.items() if k in _INHERITED or k.startswith("LC_")}
    environ.update({
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_GRAFT_FILE": os.devnull,
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "",
        "SSH_ASKPASS": "",
    })
    environ.update(extra or {})
    return environ


def run(args: Sequence[str], *, git_dir: Path | None = None, work_tree: Path | None = None,
        network: bool = False, stdin: bytes | None = None, timeout: float | None = None,
        environ: Mapping[str, str] | None = None) -> subprocess.CompletedProcess:
    """Run `git args` under the policy, against `git_dir` exactly or the repository at `work_tree`.

    Output is bytes. Without `network`, nothing reaches a remote and no
    lazy fetch happens. Raises subprocess.TimeoutExpired past `timeout`
    and OSError when Git cannot be started.
    """
    command = ["git", *SETTINGS, *(() if network else _OFFLINE), "--no-optional-locks"]
    if git_dir is not None:
        command.append(f"--git-dir={git_dir}")
    if work_tree is not None:
        command += ["-C", str(work_tree)]
    extra = dict(environ or {})
    if not network:
        extra["GIT_NO_LAZY_FETCH"] = "1"
    return subprocess.run([*command, *args], input=stdin, capture_output=True, env=environment(extra),
                          timeout=timeout, check=False)


def unsafe_config(git_dir: Path) -> list[str]:
    """Keys of the repository's own configuration that would make Git run a program or fetch.

    Reads the shared `config`, and a worktree's own configuration, as
    files, never following includes. An unreadable or unparsable file counts as unsafe.
    """
    found = []
    common = git_dir
    with contextlib.suppress(OSError):  # a linked worktree keeps the shared configuration in its common dir
        common = git_dir / (git_dir / "commondir").read_text().strip()
    for path in dict.fromkeys((common / "config", git_dir / "config.worktree", git_dir / "config")):
        if not os.path.lexists(path):
            continue
        listing = run(["config", "--file", str(path), "--no-includes", "--name-only", "--list", "-z"])
        if listing.returncode != 0:
            found.append(f"{path} (unreadable)")
            continue
        found += [key for key in listing.stdout.decode(errors="replace").split("\0")
                  if key and _UNSAFE.fullmatch(key.lower())]
    return found


def detail(result: subprocess.CompletedProcess) -> str:
    """Git's own error message, or its exit code when it printed none."""
    return result.stderr.decode(errors="replace").strip() or f"exit {result.returncode}"
