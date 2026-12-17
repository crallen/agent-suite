---
name: council-review
description: Review a change or PR with reviewers from several model providers in one round, reporting merged findings without fixing anything
argument-hint: [PR number or URL, or base ref, then paths (optional); reviewer models (optional)]
disable-model-invocation: true
---

Put one change in front of independent reviewers on different model providers, once, and merge what they find into one report. This is read-only: edit, commit, push, and post nothing. Different model families miss different things, so where they agree and where they split is the report's point. Other skills' files named below sit in the skills directory that holds this one: `council/reference/reviewers.md` is `<skills dir>/council/reference/reviewers.md`.

## 1. Pick the target

Reviewer models named in the request go to seating, not to the target. Run `git fetch origin` when the repository has a remote. Then take one mode, and get its diff through `review-diff.sh` in the `code-review-checklist` skill's directory, run from the project root:

| Mode | When | Script call | Reviewers diff with | Reviewers read files from |
|---|---|---|---|---|
| PR | a number, `#n`, or PR URL | `sh <dir>/scripts/review-diff.sh origin/<base> <head> [paths]`, after `gh pr view <n> --json title,body,baseRefName,headRefOid` and `git fetch -q origin <baseRefName> pull/<n>/head` | `git diff origin/<base>...<head>` | `git show <head>:<path>`; the working tree is not the PR |
| Base ref | a ref that resolves, optionally followed by paths | `sh <dir>/scripts/review-diff.sh --select <ref> [paths]` | `git diff <ref>...HEAD` | the working tree |
| Branch | nothing named, and HEAD has commits the default branch lacks (`origin/<default>`, else local `main` or `master`) | `sh <dir>/scripts/review-diff.sh --select <that branch>` | `git diff <that branch>...HEAD` | the working tree |
| Pending | nothing named, and no such commits | `sh <dir>/scripts/review-diff.sh` | `git diff HEAD` plus `git ls-files --others --exclude-standard` | the working tree |

A request naming only paths is not a target here: say to add a base ref or PR, and stop. When the script prints `REVIEW BLOCKED` or a line in parentheses, relay it and stop. Repeat a leading `Note:` line in the report, and carry a `Focus:` line into the brief's intent.

## 2. Seat the council

Seat three reviewers as `council/reference/reviewers.md` says. Each gets this brief, with the absolute paths of the `code-review-checklist` and `security-analysis` SKILL.md files filled in and their directories made readable as that reference describes:

```
Review only. Edit, commit, push, and comment on nothing; start no subagents.
Repo: <absolute path>    Diff: <the mode's diff command>    Read files: <the mode's file source>
Intent: <PR title and body, or one or two sentences from the conversation>

Review the change for quality by <code-review-checklist path> and for security by
<security-analysis path>; read both first. Read the surrounding code. Report real
problems only, each with file and line, why it matters, and the fix.

Reply: SCORE: <n>/10, then one line per finding:
F1 [code|security] [<severity from that rubric>] <file>:<line> <issue>. Fix: <fix>
```

Start every seat in parallel and wait for all of them. Check each finding against the code, read from the mode's file source, before it goes in the report; a finding the code contradicts is dropped and listed with the reason.

## 3. Report

In the conversation only. Rank severities on one scale: 1 CRITICAL; 2 HIGH or WARNING; 3 MEDIUM; 4 LOW or INFO.

1. **Scores**: one line per seat with its model, noting any fallback; `no score` where a reviewer gave none.
2. **Findings**, by rank, each tagged `[code]` or `[security]` with its location and the seats that raised it (`3/3`, `Codex only`). A finding raised by several seats appears once, at the highest rank any gave it.
3. **Disputed**: findings whose seats' ranks differ by two or more, each with the spread.
4. **Dropped**: findings the code contradicts, one line each with the evidence.
