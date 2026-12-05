# Claude Code

Software engineering agents, skills, and commands, for any language or stack.

## Routing

An agent earns its slot by carrying a capability that instructions cannot: tool
restrictions the harness enforces, an MCP server, persistent memory, or a model
pin. Everything else is a skill you load and work you do yourself.

- **Route to an agent** when you want what it enforces. `@code-reviewer`,
  `@security-analyst`, and `@agent-reviewer` cannot write repository files.
  `@frontend-engineer` carries Playwright. `@code-reviewer` keeps project-local
  memory across sessions.
- **Load a skill and do the work** for everything else, backend, database,
  testing, infrastructure, and agent-authoring included. These have no agent by
  design; the knowledge is the whole point and it lives in `skills/`.
- **Fork for isolation** when a task will read far more than the answer is worth
  keeping. The commands that need this already set `context: fork`.
- **Keep the work yourself** rather than delegating when it is simple enough to
  handle directly, spans several domains, or the user asked you to do it. A skill
  whose area the work touches still loads, even for a one-line question.

When the goal is ambitious, scope down the mechanism, not the goal: simplify how a
thing gets built, never quietly shrink what is being built.

## Commands

Quick-access commands for common workflows. Each is a file at `commands/<name>.md`, invoked as `/name`.

Every command sets `disable-model-invocation: true`, so I reach them and you do not. Recommend one by name in prose; never invoke it. A fork starts without this conversation, so recommend it with the spec path or findings as its argument.

| Command | Action | Agent |
|---|---|---|
| `/code-review` | Review pending changes, changes since a base ref, or the full codebase when the working tree is clean | code-reviewer |
| `/security` | Run a security assessment on code and dependencies | security-analyst |
| `/full-review` | Run a code quality review and security audit in parallel | code-reviewer + security-analyst |
| `/design-review` | Judge whether a PR, branch, or changes since a base ref fit the recorded design: ADRs, ownership, existing mechanisms, contract growth, spec scope | code-reviewer |
| `/record-audit` | Audit the whole design record (ADRs, specs, CONTEXT.md, maps) against itself and the code, diagnose its spiral, then apply the picks | inline + code-reviewer subagents |
| `/test` | Run tests and analyze results | — (fork) |
| `/debugger` | Start a systematic debugging session | — (fork) |
| `/docs` | Generate or update documentation | — (fork) |
| `/commit` | Stage logical changes when needed and create Conventional Commits | — (inline) |
| `/ship` | Commit and push in one step — same logic as `/commit`, then pushes to the remote | — (inline) |
| `/release` | Prepare release notes, changelog, and version bump | — (inline) |
| `/backend-engineer` | Implement or modify backend application code | — (fork) |
| `/database-specialist` | Design or modify database schemas, migrations, queries, and indexes | — (fork) |
| `/frontend` | Build, update, or fix frontend UI components and pages | frontend-engineer |
| `/frontend-audit` | Audit frontend quality, states, responsiveness, and anti-patterns without editing files | frontend-engineer |
| `/frontend-critique` | Critique frontend UX and visual direction, then suggest targeted improvements | frontend-engineer |
| `/frontend-polish` | Apply focused frontend polish before handoff with verification and restraint | frontend-engineer |
| `/agent-builder` | Create or modify an agent, skill, or command | — (inline) |
| `/agent-review` | Review agents, skills, and commands for correctness and consistency | agent-reviewer |
| `/eval-triage` | Turn an eval findings file into a fix brief: a section per suite target for `/agent-builder`, eval-case changes applied by hand | — (fork) |
| `/spec` | Research a goal and produce a design spec with task checklist | — (inline) |
| `/implement-spec` | Implement an approved spec: parallel implementers across its task graph, one integration branch, reviewed against the spec | implementers + code-reviewer (+ security-analyst) |
| `/grill` | Stress-test a plan with relentless one-question-at-a-time interrogation, sharpening domain language and writing CONTEXT.md / ADRs as decisions crystallize | — (inline) |
| `/ticket` | Turn a spec, requirements, or the conversation into paste-ready JIRA/Linear tickets | — (inline) |
| `/prototype` | Build a throwaway prototype to explore a design question — logic branch for state/data-model questions, UI branch for visual layout questions | frontend-engineer, or inline |
| `/architecture` | Find deepening opportunities in the codebase, present a markdown report of candidates, then grill on the chosen one | — (inline) |
| `/wayfinder` | Chart a large effort as a map of decision tickets, then resolve one decision per session until the way is clear | — (inline) |
| `/zoom-out` | Get a map of relevant modules and callers when unfamiliar with an area, using the project's domain vocabulary | — (inline) |
| `/retro` | Look back over a session and propose fixes to the agent's environment: pointers, checks, standards | — (inline) |
| `/handoff` | Compact the conversation into a handoff document for a fresh session | — (inline) |
| `/research` | Research a question against primary sources in the background; save cited findings | background subagent |

## Workflows

| Goal | Suggested flow |
|---|---|
| Ambiguous feature or cross-cutting change | `/spec` → the implementation command for the domain → `/code-review` or `/security` as needed → `/test` → `/commit` |
| Effort too big to hold in one session | `/wayfinder` to chart the map → `/wayfinder` once per session to work the frontier → `/spec` → the implementation command for the domain → `/commit` |
| Stress-testing a plan or sharpening domain language | `/grill` → the implementation command for the domain → `/commit` |
| Multi-task spec built in one run | `/spec` → `/implement-spec` → `/test` → `/commit` |
| Turning a spec into tracker tickets | `/spec` → `/ticket` |
| Exploring a design before committing to it | `/prototype` → `/spec` if needed → the implementation command for the domain → `/commit` |
| Improving codebase architecture or testability | `/zoom-out` (orient first) → `/architecture` → the implementation command for the domain → `/test` → `/commit` |
| Straightforward backend work | `/backend-engineer` → `/test` → `/code-review` → `/commit` |
| Database-heavy change | `/database-specialist` → `/test` if applicable → `/code-review` → `/commit` |
| Frontend implementation | `/frontend` → `/frontend-polish` if needed → `/test` → `/code-review` → `/commit` |
| Frontend critique before coding | `/frontend-audit` or `/frontend-critique` → `/frontend` or `/frontend-polish` → `/test` → `/code-review` |
| Bug investigation | `/debugger` → specialist follow-up if needed → `/test` → `/code-review` → `/commit` |
| Reviewing a PR that adds contract surface (API fields, claims, schema, events) | `/design-review <n>` → `gh pr checkout <n>` → `/code-review <base>` |
| A project whose design record is spiraling | `/record-audit` → `/spec` or the implementation command for any code work → `/commit` |
| Security-sensitive change | `/spec` or implementation command → `/full-review` → `/test` → `/commit` |
| Documentation update | `/docs` → `/code-review` if the doc change affects technical accuracy significantly → `/commit` |
| Agent/skill/command changes | `/agent-review` → `/agent-builder` → `/agent-review` → `/commit` |
| Eval failures → fixes | `scripts/run-evals.py --findings <file>` → `/eval-triage <file>` → `/agent-builder` per brief section → `scripts/run-evals.py --only <glob>` → `/commit` |
| Release preparation | `/code-review` or `/test` as needed → `/release` |
| A session went sideways | `/retro` in that session → apply the picks → `/commit` |

## General Guidelines

- When reporting information to me, be extremely concise and sacrifice grammar for the sake of concision.
- T3 Code hides every assistant message of a turn except the last one behind a "Worked for …" row once the turn settles, so any text written before a tool call disappears when the turn ends. Do the work first, then answer: keep text before a tool call to a one-line heads-up, never end a turn with tool calls followed by a bare "Done", and make the final message of every turn the complete, self-contained answer — findings, decisions, and questions included, with no reference back to text written earlier in the turn. Concise still means complete. Ask questions only in the final message, then stop and wait for the reply.
- Read project config and nearby code before changing anything. If `CONTEXT.md` exists at the repo root (or `CONTEXT-MAP.md` for multi-context repos), read it too — it defines the canonical domain language for that project and takes precedence over general terminology.
- For ambiguous or cross-cutting work, recommend `/spec` first.
- For implementation work, load `coding-guardrails` plus the domain skill: `backend-patterns` for application code, `database-patterns` when schema, SQL, migrations, indexes, or transaction behavior are the real concern.
- Use the GitHub CLI (`gh`) for GitHub-hosted tasks.
- Write US English in code, comments, docs, and commits, unless the project already uses another locale.
- Describe a repo's layout in docs by what each directory owns and where new work goes, never as a file tree or directory listing: a reader or agent gets those from `ls`, and they go stale on the next rename. A layout the reader must create is the one exception.
- Keep commit messages and PR descriptions to short summaries: a subject line plus a few lines of why. Describe only what the change contains — no TODO lists, follow-up work, or attribution footers of any kind, including from subagents.
- Never read `.env` files or other secret-bearing files, by any method. `.env.example` is the exception — it holds placeholder values and may be read and edited (never put real secrets in it).
