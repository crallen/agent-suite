"""Eval fixtures: validation, scratch repositories, Git preparation and overlays."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from eval_results import SetupError


def named_fixture(evals: Path, value: object, where: str) -> Path:
    """The fixture directory a routing entry's or behavior case's `fixture`
    key names: a path relative to evals/, inside it, holding before/."""
    if not isinstance(value, str) or not value:
        raise SetupError(f"{where}: fixture is a path under evals/")
    if Path(value).is_absolute():
        raise SetupError(f"{where}: fixture {value!r} must be relative to and under evals/")
    fixture = evals
    for part in Path(value).parts:
        fixture = fixture / part
        if fixture.is_symlink():
            raise SetupError(f"{where}: fixture {value!r} uses a symlink")
    fixture = fixture.resolve()
    if not fixture.is_relative_to(evals.resolve()):
        raise SetupError(f"{where}: fixture {value!r} is not under evals/")
    if not (fixture / "before").is_dir():
        raise SetupError(f"{where}: fixture {value!r} needs a before/ directory under evals/")
    reject_symlinks(fixture, where)
    return fixture


def reject_symlinks(fixture: Path, where: str) -> None:
    """Fixtures are copied into scratch with links followed, so a link could
    pull anything on this machine, a .env included, where the model can read it."""
    for part in ("before", "branch", "main", "after"):
        top = fixture / part
        if top.is_symlink():
            raise SetupError(f"{where}: fixture {part}/ is a symlink")
        for dirpath, dirnames, filenames in os.walk(top):
            for name in dirnames + filenames:
                if (Path(dirpath) / name).is_symlink():
                    rel = (Path(dirpath) / name).relative_to(fixture)
                    raise SetupError(f"{where}: fixture holds a symlink, {rel}")


FIXTURE_IDENTITY = (("user.name", "evals"), ("user.email", "evals@localhost"))


def _fixture_git_env() -> dict[str, str]:
    """No GIT_* variables from a calling hook, and no global or system
    config, so signing, hooks, or templates on this machine stay out."""
    env = {"PATH": os.defpath}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    return env


def prepare_fixture(fixture: Path | None, scratch: Path, stage: bool) -> None:
    """Make `scratch` a git repo holding the case's fixture.

    The repo gets the fixed identity in its local config; before/ becomes
    exactly one commit on main. A branch/ directory becomes one commit on a
    `feature` branch cut from it, and a main/ directory one commit on main
    after the cut, so main has moved on; the repo is left on `feature` when
    branch/ exists. after/ is then copied over as uncommitted changes,
    staged when `stage` is set. With no fixture the repo is left empty, with
    the identity and no commit.
    """
    env = _fixture_git_env()

    def run_git(*args: str) -> None:
        subprocess.run(["git", "-C", str(scratch), *args], env=env, check=True,
                       capture_output=True)

    run_git("init", "-q", "-b", "main")
    for key, value in FIXTURE_IDENTITY:
        run_git("config", key, value)
    if fixture is None:
        return
    shutil.copytree(fixture / "before", scratch, dirs_exist_ok=True)
    run_git("add", "-A")
    run_git("commit", "-q", "-m", "Initial commit")
    branch, later = fixture / "branch", fixture / "main"
    if branch.is_dir():
        commit_overlay(run_git, branch, scratch, ("-b", "feature"), "Branch commit")
    if later.is_dir():
        commit_overlay(run_git, later, scratch, ("main",), "Main moves on")
    if branch.is_dir() and later.is_dir():
        run_git("checkout", "-q", "feature")
    after = fixture / "after"
    if after.is_dir():
        # shutil.copy, not the default copy2: a kept mtime can match the
        # committed file's, and git then misses a same-size edit.
        shutil.copytree(after, scratch, dirs_exist_ok=True, copy_function=shutil.copy)
        if stage:
            run_git("add", "-A")


def commit_overlay(run_git, overlay: Path, scratch: Path,
                   checkout: tuple[str, ...], message: str) -> None:
    """Run `git checkout -q <checkout>`, copy `overlay` over the tree, and
    commit it as `message`."""
    run_git("checkout", "-q", *checkout)
    shutil.copytree(overlay, scratch, dirs_exist_ok=True, copy_function=shutil.copy)
    run_git("add", "-A")
    run_git("commit", "-q", "-m", message)
