---
name: catch-up
description: Return to stale work — decide whether it still matters, bring it current or retire it, then brief me in plain English
argument-hint: [PR, branch, or handoff document (optional)]
disable-model-invocation: true
---

Get me back into work I left a while ago, or clear it away if it no longer earns my attention. The work is the PR, branch, handoff document, or prior thread (when the host can read threads) named in the request; with none named, it is this conversation's branch and its PR.

## 1. Gather the current state

Run `git fetch origin` and `git status --short --branch`, then read the work's goal, its PR and review threads, and the default branch's commits and merged PRs since the work diverged.

## 2. Choose a disposition

- **Drop** when the evidence is clear: the PR already merged or closed, the problem no longer exists on the default branch, another merged or further-along PR solves it, or it is too small to be worth my time now. Cite the commit, PR, or line that shows it.
- **Rework** when the goal still holds but the default branch moved under it: APIs, types, schemas, or ownership boundaries changed, the touched code was moved or deleted, or landing it would restore old behavior or create a second way to do one thing. A clean rebase does not prove the design still fits.
- **Continue** otherwise, and whenever Drop is a close call.

## 3. Act within what this invocation authorizes

When the user invoked this skill, by name or through a chain, that authorizes local, recoverable work on this work's own branch, and nothing outward-facing beyond one push.

- **Continue:** when the branch has a remote, first bring it up to the freshly fetched remote head, keeping any unpushed local commits, then rebase onto the fetched default branch. When the checkout has uncommitted edits, do this in a worktree under the system temp directory, and report its path and that the original checkout is unchanged. Resolve conflicts toward the newer invariants, compare intent with `git range-diff`, and run the checks for the touched area. Push only to a branch with an open PR of mine, with `--force-with-lease=<branch>:<that remote head's SHA>`. A branch with no PR stays local.
- **Rework:** change nothing; describe the smallest rewrite that would fit.
- **Drop:** stop processes and resources this work started, by the handle recorded when it started (task id, PID whose command line you checked, database or branch name), never by port or name pattern. Leave uncommitted edits, shared data, and anything without a recorded handle in place and list them.

Closing a PR or issue, commenting on anyone's PR, deleting a remote branch, and merging wait for my answer: propose each in the brief with your recommendation. When the work lost to a colleague's open PR, the proposal includes a comment on their PR linking mine and asking them to tell me directly if theirs stalls.

## 4. Brief me

Plain English I can scan in fifteen seconds, with no commit log or diff narration:

- **Disposition:** Drop, Rework, or Continue, and the evidence in one line.
- **What this is:** the problem and why it matters now, in one sentence.
- **Where it stands:** PR link, what is built, the rebase and push result, and live CI and review state.
- **What's left:** one to three real blockers or remaining tasks.
- **Next step:** one action or decision, your recommendation first, including any proposal from step 3 awaiting my answer.
