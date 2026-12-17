---
name: council
description: Review a change with reviewers from several model providers in rounds, fixing real findings until all approve
argument-hint: [target score N, reviewer models, or focus (optional)]
disable-model-invocation: true
---

Put the current change in front of a council of independent reviewers, each on a different model provider, and iterate until they agree it is sound. Different model families miss different things; that disagreement is the point.

## 1. Settle the change first

Fix the open review findings on its PR, if it has one, and known issues, replying to nobody on the PR, and run the checks for the touched area, so the council spends its attention on what nobody has caught yet. Run `git fetch origin`, find the base with `git merge-base HEAD origin/<default branch>`, and note `git diff --shortstat <base>` as the starting size.

## 2. Seat the council

Three reviewers, one flagship model from each of three providers, at high reasoning effort. Models named in the request win, then any council the user's or project's instructions name, then each provider CLI's default model. Reach another provider through the harness's delegation tool where it supports that provider, or through the provider's CLI in read-only mode (`council/reference/reviewers.md`). When fewer than three providers are reachable, fill the empty seats with fresh-context reviewers on a provider already seated, and say in the report which seats fell back.

Each reviewer gets the same brief:

```
Review only. Edit, commit, push, and comment on nothing; start no subagents.
Repo: <absolute path>    Base: <sha>; review `git diff <base>` plus untracked files
Intent: <one or two sentences>    Out of scope: <areas>    Checks: <results>

Read the surrounding code. Report real bugs, broken callers, and mismatches with the
intent; skip style unless it hides a bug. Flag unneeded code and tests that add no
signal. Ask for a test only by naming the realistic regression it would catch and why
existing checks miss it; a narrow fix or UI polish proven another way loses no points.

Reply: SCORE: <n>/10, then one line per finding:
F1 [blocker|should|nit] <file>:<line> <issue>. Fix: <smallest fix>
```

## 3. Run rounds

Start every seat in parallel and let the whole round finish before editing anything. Check each finding against the code yourself as it arrives; a reviewer's severity is a claim, not a verdict.

- **Real blocker or should:** make the smallest fix that resolves it, preferring to delete or narrow code over adding helpers or options, and prove it.
- **Wrong:** record the evidence (`file:line`, a test, command output) for the next brief.
- **Nit, or a test that names no realistic regression:** decline in one line.

Rerun the checks and `git diff --shortstat <base>`. When review fixes have grown the change meaningfully past its starting size, stop and ask before going further. Otherwise run another round, sending each seat its original brief plus what changed and what was disputed with evidence, and asking it to mark each old finding `resolved` or `still open` and to review only the changed code.

The council is done when every seat scores at least the target N (9 when none was given) with no open blocker or should. A finding you disputed with evidence that its reviewer still marks `still open` is a split, not a reason for another round. After three rounds without agreement, stop: a round limit is not approval.

## 4. Report

In the conversation, not on the PR: a score table with one column per round and one row per seat, naming the model behind each seat and any fallback; the starting and final diff size; each fix made; and each declined finding with the one-line reason. Write `no score` where a reviewer gave none. When the council ended split, give each side in two or three lines and recommend which to take.
