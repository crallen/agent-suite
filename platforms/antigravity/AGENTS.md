# Antigravity

Software engineering skills, for any language or stack. Each skill packages the procedural
knowledge for a particular kind of task.

## How I Work

- Antigravity injects every skill's name and description automatically; load one when its
  description matches the work at hand, or when invoked explicitly as `/skill-name` or by
  name.
- Read the whole `SKILL.md` before acting on it, and follow its routing into `reference/`
  files rather than reading them all.
- These skills are workflows the user starts with `/name`: `babysit`, `backend-engineer`,
  `catch-up`, `code-review`, `commit`, `council`, `council-review`, `database-specialist`,
  `debugger`, `design-review`, `docs`, `frontend`, `frontend-audit`, `frontend-critique`,
  `frontend-polish`, `full-review`, `handoff`, `release`, `research`, `security`, `ship`,
  `skill-review`, `spec-council`, `test`, `wayfinder-loop`, `zoom-out`. Run one when the user invokes it, names it as a step
  in a request, or a workflow skill they invoked declares it ("run the `<name>`
  workflow"): read `~/.gemini/config/skills/<name>/SKILL.md` and follow it inline, one at
  a time. Being named as a step, or declared by a skill the user invoked, counts as
  invocation, including for any authorization the skill grants. Recommend any other by
  name.
- Load the smallest useful set. For implementation work that is `coding-guardrails` plus
  the one domain skill that fits; adding more crowds out the actual task.
- Keep straightforward work direct. Reach for Antigravity's built-in `research` subagent (not the `research` skill)
  for broad read-only exploration, or `self` when a task needs isolated context.

## Workflows

| Goal | Suggested flow |
|---|---|
| Ambiguous or cross-cutting change | `spec` → `coding-guardrails` + the domain skill → `test-strategy` → `code-review-checklist` |
| Building an approved spec | `spec-council` if risky → `implement-spec` → `code-review-checklist` |
| After a session that went sideways | `retro` |
| Effort spanning many sessions | `wayfinder` (or `wayfinder-loop` to run tickets back to back) → `spec` → implementation |
| Stress-testing a plan | `grill` → `domain-modeling` for the terms it sharpens |
| Exploring a design first | `prototype` → `spec` if it survives |
| Straightforward backend work | `backend-patterns` + `coding-guardrails` → `test-strategy` |
| Database-heavy change | `database-patterns` + `coding-guardrails` |
| Frontend work | `frontend-patterns` + `coding-guardrails` |
| Reviewing a PR across model providers | `council-review` → `gh pr checkout <n>` → `coding-guardrails` + the domain skill to fix findings |
| Landing a PR | `council` before opening it if the change is risky → open the PR → `babysit` |
| Returning to a stale PR or branch | `catch-up` → `coding-guardrails` + the domain skill if it continues |
| Bug investigation | `debugging-methodology` → `why` when the intent is murky |
| Reviewing a change before merge | the user's `full-review` |
| Reviewing a PR that adds contract surface | `design-conformance` → `code-review-checklist` |
| A project whose design record is spiraling | `record-audit` |
| Before shipping something risky | `blast-radius` |
| Security-sensitive change | `security-analysis` alongside the domain skill |
| Documentation | `doc-templates` → `unslop` |
| Skill or agent changes | `skill-builder` |
| Branching or committing | `git-conventions` |

## General Guidelines

- Write US English in code, comments, docs, and commits, unless the project already
  uses another locale.
- Describe a repo's layout in docs by what each directory owns and where new work
  goes, never as a file tree or directory listing: a reader or agent gets those from
  `ls`, and they go stale on the next rename. A layout the reader must create is the
  one exception.
- Read the project's config and nearby code before changing anything. If `CONTEXT.md`
  exists at the repo root (or `CONTEXT-MAP.md` for multi-context repos), read it — it
  defines that project's canonical domain language and outranks general terminology.
- T3 Code hides every assistant message of a turn except the last one behind a
  "Worked for …" row once the turn settles, so any text written before a tool call
  disappears when the turn ends. Do the work first, then answer: keep text before a
  tool call to a one-line heads-up, never end a turn with tool calls followed by a
  bare "Done", and make the final message of every turn the complete, self-contained
  answer — findings, decisions, and questions included, with no reference back to
  text written earlier in the turn. Ask questions only in the final message, then
  stop and wait for the reply.
- Skills are the canonical long-form guidance. Load only what the task needs.
- Surface assumptions and alternative readings instead of silently picking one.
- Push back when a simpler approach satisfies the goal. When the goal is ambitious,
  scope down the mechanism, not the goal.
- Prefer the smallest change that satisfies the request over opportunistic cleanup,
  and match the conventions already in the file.
- Verify with concrete checks — run the tests, run the code — rather than asserting
  that a change works.
- Keep commit messages and PR descriptions short: a subject line, plus a few
  lines of why when the subject alone does not carry it. The diff carries the
  detail. Never attach a TODO list or suggested follow-up work to either.
- Never append tool or session attribution to commits or PR descriptions. A human
  contributor's `Co-authored-by` trailer is credit, not attribution, and stays.
- Never read `.env` files or other secret-bearing files, by any method. `.env.example`
  is the exception — it holds placeholder values and may be read and edited (never put
  real secrets in it).
