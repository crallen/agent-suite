---
name: handoff
description: Compact this conversation into a handoff document a fresh session can pick up
argument-hint: [what the next session will focus on (optional)]
disable-model-invocation: true
---

Write a handoff document that lets a fresh agent continue this work, and save it to the system temp directory, outside the workspace. Report the path.

Start by running `git status --short --branch` for the current repository state. Open the document with the current date and time, and a note that every claim held only then: the next agent rechecks branches, PRs, and issues before acting on them. Cover the goal, the current state, the decisions made and why, and the next step. Point at anything already captured elsewhere (specs, ADRs, issues, commits, diffs) by path or URL rather than copying it. Add a "Suggested skills" section naming the skills the next agent should load. Replace every secret and personal identifier with `<REDACTED>`.

If the request names a focus, tailor the document to it.
