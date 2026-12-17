---
name: full-review
description: Run code, security, and design reviews of a change in parallel and merge them into one report
argument-hint: [base ref, paths, or both (optional)]
disable-model-invocation: true
---

Review one change three ways and merge the results into one report. This is read-only; edit nothing.

## Target

Take the target from the request: a base ref, paths, or both. A PR number or URL is not a target here; tell the user to check the PR out first and run this again, and stop. With no target, find the default branch `D`: `git symbolic-ref --short refs/remotes/origin/HEAD | sed 's@^origin/@@'`, else whichever of `main` or `master` exists, and use `origin/D` where it exists. When `git rev-list --count <D>..HEAD` is above zero, the target is that ref; otherwise it is empty, which means the pending changes. When there are no commits ahead and `git status --short` is empty, tell the user there is no change to review, and stop.

## Reviews

Write a one- or two-sentence intent for the change, taken from the conversation: what it is meant to do and why. With no stated intent, say so in the intent rather than guessing one.

Then run the `code-review`, `security`, and `design-review` workflows, in parallel where the harness can, giving each the same target and the intent. Design review takes no paths: give it the base ref alone, or no target, and name the paths in its intent.

## Report

Merge the three reports into one, in this order:

1. **Design verdict**, from design review, with its `## Paths` (one per plausible use) when the verdict is provisional.
2. **Findings**, from code and security review, ranked CRITICAL, then HIGH or WARNING, then MEDIUM, then LOW or INFO, each tagged `[code]` or `[security]` with its location. A finding at the same location with the same issue appears once, under both tags, ranked at the higher of its two severities.
3. **Design findings**, as design review grouped them by check, tagged `[design]`; it grades none, so leave them unranked.
4. **Blocking questions** from design review.
5. **Reviews run**: one line naming how each review ran, on an agent or inline. Relay any `REVIEW BLOCKED` message verbatim; the other reviews still report.
