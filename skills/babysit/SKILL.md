---
name: babysit
description: Watch a pull request through CI and review, fixing real findings until it is ready to merge
argument-hint: [PR number or URL, and "merge" to merge when ready (optional)]
disable-model-invocation: true
---

Stay with a pull request until it is ready: CI green, every review finding fixed or answered, and the branch current with its base. The PR is the one named in the request; with none named, it is the current branch's PR.

When the user invoked this skill, by name or through a chain, that authorizes pushing fixes to the PR's branch, force-pushing it after a rebase under the lease in step 5, and replying to and resolving review-bot threads. Replies to human reviewers are drafted in the report for approval. Merging happens only when the request says to merge.

## Start

Record the PR's size as `git diff --shortstat <base>...<head>`, the baseline for the size guard. Load the `git-conventions` skill before committing a fix.

## Waiting

Wait with the harness's pull-request watcher when it has one, and stop it before reporting, asking a question, or handing back. Without one, block on a single command such as `gh pr checks <pr> --watch`, then re-read the reviews. When checks have finished and a review is still pending, report the PR as waiting on review, naming what is pending, and stop. A wake that needs nothing from you ends quietly, with no comment on the PR.

## Each wake

1. **Read what is new.** Only checks, reviews, and comments on the current head count; findings against an older push may already be moot. Read the repo's own guidance for its review bots, if it has any, before answering them.
2. **Triage CI.** Read the failing log. A failure the diff could cause is a real break; one that recurs on the base branch or clears on a rerun is a flake to rerun once and report, not to fix.
3. **Verify each finding** against the code before changing anything. A bot's claim is a lead, not a fact.
   - **Real:** make the smallest fix, preferring to delete or narrow code, and prove it before pushing. Keep a new test only if it meets the repo's bar for permanent tests.
   - **Wrong or low value:** gather the evidence (`file:line`, a test, output).
   - **Answering:** on a review-bot thread, reply with the fix or the evidence, then resolve it. On a human reviewer's thread, put the draft reply in the report and leave the thread open.
   - **Advisory bots** never hold up readiness: fix a real bug they catch, and do not wait on them.
4. **Guard the size.** When review fixes grow the PR meaningfully past the baseline, stop and ask before going further.
5. **Check the base.** Run `git fetch origin` before calling it ready. Rebase when the PR is behind or conflicting, or when new base commits touch its files: start from the PR branch's freshly fetched remote head, rebase that onto the base, rerun the checks, and push with `--force-with-lease=<branch>:<that head's SHA>`. A rejected push means someone else pushed; fetch and start this step over.

## Finish

Ready means: required checks green on the current head, no unresolved thread or outstanding change request, and the branch current with its base. When another PR makes this one obsolete, stop and say so with the link; ask before closing it.

Report the PR link and head SHA, its state (ready, merged, waiting on review, waiting on a human, or blocked and why), each fix with its proof, each dismissed finding with its reason, and any reply to a human reviewer awaiting approval.
