---
description: Audit a whole project's design record (ADRs, specs, CONTEXT.md, wayfinder maps) against itself and the code, name the spiral it is in, then triage owner-picked changes
agent: architect
---

Run a design audit. Load the `design-audit` skill and follow its steps; load `domain-modeling` for the ADR and glossary rules the apply step uses.

Pick the mode from the argument:

- **A path to an existing audit report**: skip to step 7 on that report. Re-read each picked finding's citation before applying it, and mark it stale in the triage log when the quoted text has moved.
- **Anything else**: a focus that narrows the passes to that area, or the whole project when empty.

Gather the inventory and measured facts yourself (steps 1 and 2), then run each of the six passes as a parallel `@code-reviewer` task. Give each the pass brief from `~/.config/opencode/skills/design-audit/reference/passes.md`, telling it to load the `design-audit` skill and read that file by path. For step 4, send each pass's findings to one fresh `@code-reviewer` task with the refutation brief; that is twelve tasks at most per run. A pass that fails or returns uncited findings goes under Not audited.

Write the report yourself in the format of `reference/report.md`, under `docs/audits/` or the project's existing audit directory. Running this command is the request to save it, so do not ask first. Then present the diagnosis and ranked findings and stop for the owner's picks: change nothing else in the record before a pick, and commit only when asked.

Record documents:
!`ls CONTEXT.md CONTEXT-MAP.md 2>/dev/null; find docs/adr docs/specs docs/wayfinder -name '*.md' 2>/dev/null | sort | head -80 | grep . || echo "(no ADRs, specs, or wayfinder maps)"`

Prior audits:
!`find docs/audits -maxdepth 1 -name '*.md' 2>/dev/null | sort | grep . || echo "(none)"`

Branches:
!`git for-each-ref --sort=-committerdate --format='%(refname:lstrip=2) %(committerdate:short)' refs/heads refs/remotes 2>/dev/null | head -30 | grep . || echo "(none, or not a git repository)"`

Current commit:
!`git log -1 --format='%H %cs' 2>/dev/null || echo "(no commits, or not a git repository)"`

$ARGUMENTS
