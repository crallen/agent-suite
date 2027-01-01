# Codex

Software engineering skills, for any language or stack. Each skill packages the procedural
knowledge for a particular kind of task.

## How I Work

- A skill loads **automatically** when its description matches the work at hand.
- Invoke one **explicitly** with `$skill-name` — `$why`, `$unslop`, `$blast-radius`.
- A skill marked explicit-only below is a workflow the user starts with `$name`,
  such as `$commit` or `$code-review`. Run one when the user invokes it, names it as
  a step in a request, or a workflow skill they invoked declares it ("run the
  `<name>` workflow"): read `~/.codex/skills/<name>/SKILL.md` and follow it inline,
  one at a time. Being named as a step, or declared by a skill the user invoked,
  counts as invocation, including for any authorization the skill grants. Recommend
  any other by name.
- Read the whole `SKILL.md` before acting on it, and follow its routing into
  `reference/` files rather than reading them all.

Load the smallest useful set. For implementation work that is `coding-guardrails`
plus the one domain skill that fits; adding more crowds out the actual task.

## Skills

| Skill | Description | Reach for it when |
|---|---|---|
| `architecture` | Architecture deepening workflow: find shallow modules, propose depth-increasing refactors, present markdown report of candidates, then grill on the chosen one with CONTEXT.md / ADR integration | A module feels shallow or hard to test |
| `babysit` | Watch a pull request through CI and review, fixing real findings until it is ready to merge; explicit-only | A PR is open and needs shepherding to green |
| `backend-engineer` | Implement or modify backend application code — handlers, services, validation, auth, integrations; explicit-only | Handing off straightforward backend work |
| `backend-patterns` | House rules for application-layer code — authentication apart from authorization, an acyclic import graph, where each kind of validation lives, retries matched to idempotency, and structured logs plus a metrics endpoint as defaults. Load for handlers, services, validation, auth, integrations, and app-layer refactors; pair with database-patterns when SQL behavior is the real concern. | Writing handlers, services, auth, or integrations |
| `blast-radius` | Find what a change breaks beyond its obvious callers, then prove the safety-critical fact by running code, ranking each claim on a verification ladder | About to ship a change that could break distant callers |
| `catch-up` | Return to stale work: decide whether it still matters, rebase it or retire it, then brief in plain English; explicit-only | Picking up a PR or branch left for a while |
| `ci-pipeline` | CI/CD stage order, architecture and coverage enforcement gates, auditing an inherited pipeline, per-stack reference workflows, and a discovery procedure for unfamiliar stacks | Building, auditing, or adding gates to a pipeline |
| `code-review` | Review pending changes, changes since a base ref, or the whole codebase for quality and security; explicit-only | Getting a read-only review of a change |
| `code-review-checklist` | The review rubric and report format: spec fidelity, repo-convention fit, design smells, and severity calibration | Reviewing a diff, drafting feedback on someone's change, or judging how severe a finding is |
| `coding-guardrails` | Execution guardrails for implementation work: when to ask before coding, the simplicity test, diff scope, verification targets, structure and error defaults, naming over comments. Load for any feature, fix, refactor, config change, or diff review; its references cover type design, idempotency, building reusable levers, and encoding lessons in structure. | Any implementation work — the default companion skill |
| `commit` | Stage logical changes when needed and create well-formed Conventional Commits; explicit-only | Committing the working tree |
| `council` | Review a change with reviewers from several model providers in rounds, fixing real findings until all approve; explicit-only | Wanting a cross-model review before shipping |
| `council-review` | Review a change or PR with reviewers from several model providers in one round, reporting merged findings without fixing anything; explicit-only | Wanting cross-model findings on a PR without changes |
| `database-patterns` | House rules for database work — expand/migrate/contract migrations, the constraint-per-need table, transaction boundaries chosen by invariant, and evidence-based indexing. Load for schema design, migrations, indexes, query tuning, transaction boundaries, and ORM code where database behavior is the real concern. | Schema, migrations, indexes, or query behavior |
| `database-specialist` | Design or modify database schemas, migrations, queries, indexes, and transaction boundaries; explicit-only | Handing off database-heavy work |
| `debugger` | Run a systematic debugging session on a described issue, reproducing it before theorizing; explicit-only | Handing off a bug to be reproduced and root-caused |
| `debugging-methodology` | The debugging discipline: feedback loop first, ranked falsifiable hypotheses, tagged instrumentation, a fix at a correct test seam | Chasing a bug, a failing or flaky test, or unexplained behavior, or advising someone on one |
| `design-conformance` | Judge whether a change fits the system's recorded design — ADR precedent, ownership, existing mechanisms, contract growth, spec scope — with every claim cited and a conditional path per plausible intent | Reviewing a PR that adds contract surface (API fields, claims, schema, events) |
| `design-review` | Judge whether a PR, branch, or changes since a base ref fit the system's recorded design; explicit-only | Checking a change against ADRs, ownership, and contract growth |
| `doc-templates` | Templates for READMEs, API docs, changelogs, code comments, plus Diátaxis document-type selection and global-audience prose rules, and register/naming rules — ADRs defer to `domain-modeling` | Writing a README, API doc, or changelog |
| `docker-best-practices` | The static-binary vs runtime base-image decision, multi-stage builds, layer caching, hardening, and per-stack reference Dockerfiles | Writing or shrinking a Dockerfile or Compose file |
| `docs` | Generate or update project documentation, checked against the source; explicit-only | Writing or refreshing project docs |
| `domain-modeling` | Active domain-model maintenance: terminology sharpening, CONTEXT.md glossary upkeep, which terms earn a type, and minimal ADRs — both gated by a three-part test | Pinning down terminology, or recording a hard-to-reverse decision |
| `frontend` | Build, update, or fix frontend UI components and pages; explicit-only | Handing off UI implementation |
| `frontend-audit` | Audit a frontend surface's states, accessibility, responsiveness, and anti-patterns without editing files; explicit-only | Wanting a report-only UI quality audit |
| `frontend-critique` | Critique a frontend surface's UX and visual direction, then suggest targeted improvements; explicit-only | Wanting a report-only UX and visual critique |
| `frontend-patterns` | Frontend house rules and router to references on anti-patterns, component architecture, accessibility, and responsiveness | Building or reshaping UI, or deciding where UI state belongs or how to split a component |
| `frontend-polish` | Apply a focused frontend polish pass before handoff, with verification and restraint; explicit-only | A UI works but needs a finishing pass |
| `full-review` | Run code, security, and design reviews of a change in parallel and merge them into one report; explicit-only | Wanting every review of a change before merge |
| `git-conventions` | Commit, branch, and pull-request rules — the project's own conventions first, then Conventional Commits with the type-to-bump mapping, short bodies, human credit kept and tool attribution left out, and filesystem safety for git work. Load before committing, branching, opening a pull request, or preparing a release. | Writing commits, branches, or a PR description |
| `grill` | One-question-at-a-time Socratic interrogation of a plan: frontier questioning, recommendation-first questions, codebase cross-referencing, and a shared-understanding gate — pairs with `domain-modeling` | Stress-testing a plan before committing to it |
| `handoff` | Compact this conversation into a handoff document a fresh session can pick up; explicit-only | Passing work to a fresh session |
| `implement-spec` | Implement a whole spec in one run: tasks as a task graph, parallel implementer subagents across the ready frontier in their own worktrees, one integration branch reviewed against the spec | Building an approved multi-task spec end to end |
| `prototype` | Throwaway prototype workflow — routes between a single-file HTML demo for logic/state questions and multiple UI variants for visual questions | Answering a design question with throwaway code |
| `record-audit` | Audit a whole project's design record (ADRs, specs, CONTEXT.md, wayfinder maps, roadmaps) against itself and against the code, name the spiral it is in, and end in owner-picked changes to the record | Decisions keep being reversed and the design record no longer matches the code |
| `release` | Prepare a release with changelog, version bump, and release notes from the commits since the last tag; explicit-only | Cutting a release |
| `research` | Research a question against primary sources in the background and save cited findings as Markdown; explicit-only | A question needs cited answers from primary sources |
| `retro` | Session retrospective aimed at the agent's environment, not the code: list the session's friction, then propose the navigation pointer, automated check, review standard, or steering-file cut that removes it | A session went sideways and the environment should learn from it |
| `security` | Run a security assessment on code, configuration, and dependencies; explicit-only | Getting a read-only security assessment |
| `security-analysis` | The security report format and severity matrix, a source-to-sink method, and the vulnerability categories to cover with their CWE ids. Load when performing a security review, auditing dependencies, or investigating a suspected vulnerability. | Auditing code, config, or dependencies for vulnerabilities |
| `ship` | Commit and push in one step — stage logical changes, create Conventional Commits, push; explicit-only | Committing and pushing in one go |
| `skill-builder` | Create or modify a skill — conventions, body templates, workflow-skill frontmatter, the Codex `agents/openai.yaml` policy, and the validation checklist | Adding or changing a skill in this suite |
| `skill-design` | Design principles for writing and reviewing skills well — predictability, information hierarchy, leading words, progressive disclosure, and the failure modes that make a skill unpredictable | Writing or critiquing a skill's content, or a steering file like `CLAUDE.md` or `AGENTS.md` |
| `skill-review` | Review the suite's skills and agents for correctness, consistency, permissions, and convention fit. Explicit-only: invoke as `$skill-review` | Before and after changing a skill in this suite |
| `spec` | Dialogue-to-spec workflow: scope gate, one-question-at-a-time clarification with lettered options, recommended approaches, staged design, self-review, and a dated spec file | Turning an ambiguous goal into a design spec |
| `spec-council` | Review a spec before implementation with reviewers from several model providers in rounds until all approve; explicit-only: invoke as `$spec-council` | Stress-testing a spec across model providers before implementing |
| `test` | Run the project's tests, analyze failures and coverage, and suggest fixes; explicit-only | Running and triaging the test suite |
| `test-strategy` | House rules for proving correctness — test-first vertical slices, the mock limit, coverage targets by category, test naming, and reserved fixture placeholders. Load when deciding how a change will be verified, writing or reviewing tests, or setting a coverage gate. | Choosing test types, coverage targets, or mocking approach |
| `ticket` | Spec-to-ticket splitting, story/task and bug templates, naming and identifier rules, testable acceptance-criteria rules, and JIRA/Linear platform notes | Splitting a spec into tracker tickets |
| `unslop` | Cut AI tells from any writing (puffery, AI vocabulary, punctuation/list overuse, hedging, voiceless prose), then restore a human voice | Finalizing prose a human will read |
| `wayfinder` | Multi-session effort mapping: chart a destination plus decision tickets in-repo, work the frontier one decision per session, hold unsharpened work as fog of war | Planning an effort too big for one session |
| `wayfinder-loop` | Work a wayfinder map to the end, one fresh T3 Code thread per ticket, until no decisions remain; explicit-only | A charted map should be worked through session after session |
| `why` | Reconstruct why code is shaped as it is — recover rationale from git history, PRs, issues, comments, and ADRs, each claim cited with stated confidence and gaps named | The intent behind existing code is unclear |
| `zoom-out` | Map the modules and callers around an unfamiliar area of code, in the project's domain vocabulary; explicit-only | Orienting in an unfamiliar area before changing it |

## Workflows

| Goal | Suggested flow |
|---|---|
| Ambiguous or cross-cutting change | `spec` → `coding-guardrails` + the domain skill → `test-strategy` → `code-review-checklist` |
| Building an approved spec | `$spec-council` if risky → `implement-spec` → `code-review-checklist` |
| After a session that went sideways | `retro` |
| Effort spanning many sessions | `wayfinder` → `spec` → implementation |
| Stress-testing a plan | `grill` → `domain-modeling` for the terms it sharpens |
| Exploring a design first | `prototype` → `spec` if it survives |
| Straightforward backend work | `backend-patterns` + `coding-guardrails` → `test-strategy` |
| Database-heavy change | `database-patterns` + `coding-guardrails` |
| Frontend work | `frontend-patterns` + `coding-guardrails` |
| Reviewing a PR across model providers | the user's `$council-review` → `gh pr checkout <n>` → `coding-guardrails` + the domain skill to fix findings |
| Landing a PR | `council` before opening it if the change is risky → open the PR → `babysit` |
| Returning to a stale PR or branch | `catch-up` → `coding-guardrails` + the domain skill if it continues |
| Bug investigation | `debugging-methodology` → `why` when the intent is murky |
| Before shipping something risky | `blast-radius` |
| Security-sensitive change | `security-analysis` alongside the domain skill |
| Documentation | `doc-templates` → `unslop` |
| Branching or committing | `git-conventions`, or the user's `$commit` / `$ship` |
| Reviewing a change | the user's `$code-review`, `$security`, or `$design-review` |
| Reviewing a change before merge | the user's `$full-review` |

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
- Never read `.env` files or other secret-bearing files, by any method. `.env.example` is the exception — it holds placeholder values and may be read and edited (never put real secrets in it).
