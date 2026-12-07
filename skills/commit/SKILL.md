---
name: commit
description: Stage logical changes when needed and create well-formed Conventional Commits
argument-hint: [instructions (optional)]
disable-model-invocation: true
---

Load the `git-conventions` skill and follow it.

Start by reading the repository state: `git status --short --branch`, `git diff --staged --stat`, `git diff --stat`, and `git log --oneline -5`. Then review the working tree and create appropriate Conventional Commit(s), choosing what to commit as the skill describes and following any instructions in the request.
