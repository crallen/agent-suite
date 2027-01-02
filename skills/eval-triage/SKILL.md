---
name: eval-triage
description: Turn an eval findings file into a fix brief of suite changes and hand-applied eval-case edits
argument-hint: [findings file]
context: fork
disable-model-invocation: true
---

Load the `skill-design` and `skill-builder` skills, then diagnose the eval failures in the findings file the request names and write a fix brief. If you are running without the conversation history, the findings file and the suite files it names are the whole record. Write only the brief; the fixes are applied later, a section at a time.

Start by finding the suite root, against which every path in the findings resolves: the working directory's Git root (`git rev-parse --show-toplevel`), accepted only when it holds `skills/`, `platforms/claude/` and `scripts/validate-config.py`. When it is not, fall back to the development override of the harness running the triage (`claude`, `codex` or `antigravity`): the link `${XDG_DATA_HOME:-$HOME/.local/share}/agent-suite/active/<harness>`, used only when it resolves to a directory outside that `agent-suite/versions/` and that directory's Git root passes the same test. Otherwise stop before running any script or writing any file, and report that triage needs a suite checkout: run it from inside a clone of agent-suite, or enable a development override.

## Read

If the findings file is missing, unreadable, or not the runner's JSON, stop and print the command that produces one, run from the suite root: `scripts/run-evals.py --base main --findings evals/triage/findings.json`. If its `cases` is empty, report that there is nothing to fix and write no brief.

Read the findings one case at a time, never the whole file at once (for example `jq '.cases | length'`, then `jq '.cases[N]'`). For each case, read its `case_file` and every target file it names: for routing cases each name in `targets` and each suite name in failing runs' `evidence.routes` (what loaded instead often holds the description to fix; an `expect: none` case has no targets, so what loaded is its target), at `skills/<name>/SKILL.md` or `platforms/claude/agents/<name>.md`; for behavior cases the skill its `prompt` invokes and the skills that skill loads. For a REGRESSION, also read `git diff <base sha> -- <file>` for each of those files: the change that broke it is there. A case whose case file or target file no longer exists went stale when the suite changed; it goes to Not actionable, never to a guess.

Diagnose from the quoted evidence: what loaded instead, which assertion failed, what the final text said. A case is Not actionable when it is INCONCLUSIVE, when most of its runs are errors, or when a failing run routed to a plugin's skill or agent (a route containing a colon, such as `frontend-design:frontend-design`) rather than to anything in the suite. A plugin merely listed in a run's `plugins` is not contamination on its own.

A `prose` failure comes from the skill that shaped the text, the scorer misjudging it (a limit too tight, a word-list entry that is fine in context, a scoring bug in `scripts/prose_score.py`), or both. Read the quoted spans in each failing run's `detail`, and its `evidence.final_text` when three spans cannot settle it. Spans that read as acceptable prose make an Eval case changes entry: a word-list or scorer fix verified with `uv run scripts/test_prose_score.py`, or a case limit argued from the shape that kind of text needs. When some spans are real faults, the case goes under the skill's section, and the scorer fix becomes an E entry that cites it.

## Overfitting guard

- A change to a description names the class of request it widens to, and never copies the eval prompt's wording into the description.
- A description change verifies with `--only 'routing/*'`, since routes shift between neighboring skills. A section-local glob verifies only a behavior change.
- A `prose` limit rises only for a shape the text needs, such as a template's bold labels, never to the value a failing run reached.
- Blame the eval only with at least 2 quoted failing replies and an argument that they meet the intent of the case: the comment beside it, or the spec row it encodes. Without that, the fix belongs to the suite.

## Write the brief

Write `<suite root>/evals/triage/<YYYY-MM-DD>-brief.md`, dated today. Each suite section is self-contained, since `/skill-builder` applies one at a time with nothing else in view: quote the old text it replaces. Group every case a target fails under that target's one section.

```markdown
# Eval triage — <date>, base <sha> vs head <sha>

## Suite changes (apply with /skill-builder, one section at a time)
### 1. <target> (<skill|agent>) — <file path>
- Cases: <id> (base x/y, head x/y), …
- Evidence: what loaded instead, or which assertion failed, quoted from runs
- Diagnosis: why the artifact produces this behavior
- Change: the concrete edit, with the old text it replaces
- Generalization: the class of request this widens to, beyond the eval prompt
- Verify: `scripts/run-evals.py --only '<glob>' --runs 5`, expecting <status>

## Eval case changes (apply by hand)
### E1. <case id(s)> — <file changed>
- Failing replies: at least 2, quoted
- Case intent: the spec row or comment the case encodes
- Change: the assertion, prompt, limit, word-list, or scorer edit
- Why the replies meet the intent
- Verify: the command that checks the change

## Not actionable
- <case id>: INCONCLUSIVE, error-dominated, plugin-contaminated, or its file is gone; `scripts/run-evals.py --only '<id>' --runs 5`

## Apply order
Section numbers in order, sections touching the same file grouped.
```

Every case in the findings lands in exactly one section, except that a scorer fix found while diagnosing a case in a suite section is also an E entry citing it. End by printing the brief's path and the count of entries in each section.
