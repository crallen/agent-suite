"""Affected harnesses for the local eval runner and PR report check."""

import os
import subprocess
from collections.abc import Iterator
from pathlib import Path


def _git(root: Path, *args: str) -> str:
    return os.fsdecode(subprocess.check_output(["git", *args], cwd=root))


_LINKS = Path("platforms/codex/skills")


def _link_targets(root: Path, revision: str | None) -> Iterator[Path]:
    if revision is None:
        links = root / _LINKS
        if any((root / p).is_symlink() for p in (*reversed(_LINKS.parents), _LINKS)):
            return
        if links.is_dir():
            for path in links.iterdir():
                if path.is_symlink():
                    yield path.readlink()
        return

    # Read only symlink blobs. Never check out the revision or follow a link.
    entries = _git(root, "ls-tree", "-z", revision, "--", f"{_LINKS}/")
    for entry in entries.split("\0"):
        if entry.startswith("120000 "):
            oid = entry.partition("\t")[0].split()[2]
            yield Path(_git(root, "cat-file", "blob", oid))


def _codex_skills(root: Path, revision: str | None) -> set[str]:
    skills = set()
    for link in _link_targets(root, revision):
        target = Path(os.path.normpath(_LINKS / link))
        if target.parent == Path("skills"):
            skills.add(target.name)
    return skills


_BOTH = ("claude", "codex")
_SHARED = {
    "scripts/check-eval-report.py", "scripts/eval_assertions.py", "scripts/eval_cases.py",
    "scripts/eval_coverage.py", "scripts/eval_execution.py", "scripts/eval_fixtures.py",
    "scripts/eval_harness.py", "scripts/eval_reporting.py", "scripts/eval_results.py",
    "scripts/eval_runner.py", "scripts/eval_sandbox.py", "scripts/eval_scoring.py",
    "scripts/eval_selection.py", "scripts/prose_score.py", "scripts/run-evals.py",
    "evals/routing.yaml", "evals/coverage.yaml",
}


def _affected(path: str, skills: set[str]) -> tuple[str, ...]:
    if path == "scripts/eval_mutations.py":
        return ("codex",)
    if path.startswith("skills/synced/") or path == "platforms/claude/settings.json.example":
        return ()
    for harness in _BOTH:
        if path.startswith(f"platforms/{harness}/") or path == f"scripts/eval_{harness}.py":
            return (harness,)
    if path.startswith("skills/"):
        # Claude consumes the canonical tree directly.
        return _BOTH if path.split("/")[1] in skills else ("claude",)
    if path in _SHARED or path.startswith(("evals/behavior/", "evals/fixtures/", "evals/prose/")):
        return _BOTH
    return ()


def affected_harnesses(root: Path, base: str, head: str | None = None) -> dict[str, list[str]]:
    """Map affected harnesses to sorted paths. Omit head for the local working tree."""
    areas = ("skills", "platforms/codex", "platforms/claude", "scripts", "evals",
             ":(exclude).env", ":(exclude).env.*")
    # Disable rename detection so both the old and new paths contribute.
    revisions = (base,) if head is None else (base, head)
    changed = _git(root, "diff", "--name-only", "--no-renames", "-z", *revisions, "--", *areas)
    if head is None:
        changed += _git(root, "ls-files", "--others", "--exclude-standard", "-z", "--", *areas)
    paths = set(changed.split("\0")) - {""}
    skills = set()
    if any(path.startswith("skills/") for path in paths):
        skills = _codex_skills(root, base) | _codex_skills(root, head)
    reasons = {}
    for path in sorted(paths):
        for harness in _affected(path, skills):
            reasons.setdefault(harness, []).append(path)
    return reasons
