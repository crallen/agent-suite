---
description: Audit a project's whole design record — ADRs, specs, CONTEXT.md, wayfinder maps — against itself and the code, diagnose its spiral, then apply the changes I pick
argument-hint: [focus area or pass names, or a prior report path to resume triage (optional)]
disable-model-invocation: true
---
Load `design-audit` and `domain-modeling` and follow them for this project: an audit and owner-picked changes to the record, no code changes.

Pick the mode from the argument. A path to an existing audit report means **resume**: skip to step 7 on that report, and re-read each picked finding's citation before applying it. Any other argument is a **focus**, an area of the project or pass names, that narrows the passes and goes in the report header. No argument audits the whole record.

Run each pass as a `@code-reviewer` subagent, in parallel, so the passes have no Write or Edit. It has no skill tool, so it reads the skill by path: in the pass brief and the refutation brief from `reference/passes.md`, replace `<skills dir>` with `~/.claude/skills`. Refute each pass's findings with a fresh `@code-reviewer` given the refutation brief, one per pass, so a run spawns twelve subagents at most. Write the report and run triage yourself; running this command is the request to save the report, so do not ask first.

Checked out:
!`git log -1 --format='%H (%D)' 2>/dev/null | grep . || echo "(not a git repository, or no commits)"`

Glossary:
!`ls CONTEXT.md CONTEXT-MAP.md 2>/dev/null | grep . || echo "(none)"`

Record documents:
!`find docs/adr docs/specs docs/wayfinder -type f -name '*.md' 2>/dev/null | sort | head -200 | grep . || echo "(none in docs/adr, docs/specs, docs/wayfinder)"`

Prior audit reports:
!`find docs/audits -type f -name '*.md' 2>/dev/null | sort -r | grep . || echo "(none)"`

Branches not merged into HEAD:
!`git branch -a --no-merged HEAD 2>/dev/null | grep -v -- ' -> ' | sed 's/^[* +] *//' | head -50 | grep . || echo "(none, or not a git repository)"`

$ARGUMENTS
