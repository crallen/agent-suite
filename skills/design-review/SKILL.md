---
name: design-review
description: Judge whether a PR, branch, or changes since a base ref fit the system's recorded design
argument-hint: [PR number, branch, or base ref; add "comment" for a paste-ready review comment]
agent: code-reviewer
context: fork
disable-model-invocation: true
---

Run a design review. This is read-only; edit nothing. Read the `design-conformance` skill's SKILL.md first (its directory sits beside the `code-review-checklist` skill's) and follow it.

Find the default branch `D`: `git symbolic-ref --short refs/remotes/origin/HEAD | sed 's@^origin/@@'`, else `gh repo view --json defaultBranchRef -q .defaultBranchRef.name`, else whichever of `main` or `master` exists. Then pick the target from the arguments given with this invocation and get its diff from `sh <dir>/scripts/review-diff.sh <base> [<head>]`, run from the project root, where `<dir>` is the `code-review-checklist` skill's directory (the one holding its SKILL.md). If that prints `REVIEW BLOCKED` or a line in parentheses, such as `(no changes …)` or `(… does not resolve to a commit)`, relay it and stop; a leading `Note:` line is not a stop, so repeat it in the report.

1. **PR**: a number, `#n`, or PR URL. Read `gh pr view <n> --json title,body,baseRefName,headRefOid,commits,comments,reviews`, run `git fetch -q origin <baseRefName> pull/<n>/head`, then diff `origin/<baseRefName>` against `<headRefOid>`. If the remote is not GitHub or `gh` fails, say so and stop, asking for a branch or base ref instead.
2. **Branch**: a branch other than `D` and the current branch. Diff `D` against it, and look up its PR with `gh pr view <branch>` for the body.
3. **Base ref**: any other ref that resolves (`D`, a tag, a commit). The changes on HEAD since it, with no `<head>` argument.
4. **No target, or the current branch's name**: the current branch's PR, if `gh pr view --json number,title` finds one; else HEAD since `D` when HEAD has commits `D` lacks; else the pending changes (`review-diff.sh` with no arguments).

Open the report with the target mode and the diff range you used. Run no `gh` command that writes. For cross-repo ownership, when the workspace instructions name a repo-map skill, read it; if it cannot be loaded as a skill, read its SKILL.md from the directory the harness's installed-plugins manifest names for that plugin; other cached copies are stale. If nothing matches, say so in the report. You cannot ask the user anything, so blocking questions go in the report.
