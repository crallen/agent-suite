---
name: ship
description: Commit and push in one step — stage logical changes, create Conventional Commits, push
argument-hint: [instructions (optional)]
disable-model-invocation: true
---

Load the `git-conventions` skill and follow it.

Start by reading the repository state: `git status --short --branch`, `git diff --staged --stat`, `git diff --stat`, and `git log --oneline -5`. Then create the commit(s), choosing what to commit as the skill describes for a task that also pushes and following any instructions in the request. Then push to the remote tracking branch, or with `git push -u origin HEAD` when the branch has none.
