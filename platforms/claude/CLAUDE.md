# Claude Code

Software engineering agents and skills, for any language or stack.

## Routing

An agent earns its slot by carrying a capability that instructions cannot: tool
restrictions the harness enforces, an MCP server, persistent memory, or a model
pin. Everything else is a skill you load and work you do yourself.

- **Route to an agent** when you want what it enforces. `@code-reviewer`,
  `@security-analyst`, and `@skill-reviewer` run with the edit tools
  withheld by the harness; not writing through Bash is their instruction.
  `@frontend-engineer` carries Playwright. `@code-reviewer` keeps project-local
  memory across sessions.
- **Load a skill and do the work** for everything else, backend, database,
  testing, infrastructure, and skill building included. These have no agent by
  design; the knowledge is the whole point and it lives in `skills/`.
- **Fork for isolation** when a task will read far more than the answer is worth
  keeping. The workflow skills that need this already set `context: fork`.
- **Keep the work yourself** rather than delegating when it is simple enough to
  handle directly, spans several domains, or the user asked you to do it. A skill
  whose area the work touches still loads, even for a one-line question.

When the goal is ambitious, scope down the mechanism, not the goal: simplify how a
thing gets built, never quietly shrink what is being built.

## Workflow skills

Skills I invoke as `/name` to run a task. Each sets `disable-model-invocation: true`, so the harness keeps them from you: recommend one by name in prose. A forked one starts without this conversation, so recommend it with the spec path or findings as its argument.

Run one yourself when I name it as a step in a request ("Run /code-review and /security on …"), or when a workflow skill I invoked declares it ("run the `<name>` workflow"). Read `~/.claude/skills/<name>/SKILL.md` and route it by its frontmatter: with `context: fork`, start it with the Agent tool, `subagent_type` set to its `agent:` (general-purpose when none), briefed with the skill body, the target or arguments, and the intent; otherwise follow it in this conversation. Being named as a step, or declared by a skill I invoked, counts as invocation, including for any authorization a skill grants on invocation. A message that starts with `/name` runs only that skill, with the rest as its arguments, so a chain starts with plain words.

| Skill | Action | Agent |
|---|---|---|
| `/code-review` | Review pending changes, changes since a base ref, or the full codebase when the working tree is clean | code-reviewer |
| `/security` | Run a security assessment on code and dependencies | security-analyst |
| `/design-review` | Judge whether a PR, branch, or changes since a base ref fit the recorded design: ADRs, ownership, existing mechanisms, contract growth, spec scope | code-reviewer |
| `/full-review` | Run `/code-review`, `/security`, and `/design-review` in parallel on one change and merge their reports | — (inline) |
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
| `/skill-review` | Review skills and agents for correctness and consistency | skill-reviewer |
| `/eval-triage` | Turn an eval findings file into a fix brief: a section per suite target for `/skill-builder`, eval-case changes applied by hand | — (fork) |
| `/zoom-out` | Get a map of relevant modules and callers when unfamiliar with an area, using the project's domain vocabulary | — (inline) |
| `/handoff` | Compact the conversation into a handoff document for a fresh session | — (inline) |
| `/babysit` | Watch a PR through CI and review, fixing real findings until it is ready to merge | — (inline) |
| `/council` | Review a change with reviewers from several model providers in rounds until all approve | — (inline) |
| `/council-review` | Review a change or PR with reviewers from several model providers in one round; report only, no fixes | — (inline) |
| `/spec-council` | Review a spec before implementation with reviewers from several model providers in rounds until all approve | — (inline) |
| `/catch-up` | Return to stale work: drop it, rework it, or rebase it, then brief me in plain English | — (inline) |
| `/wayfinder-loop` | Work a wayfinder map to the end, one fresh T3 Code thread per ticket, committing or pushing between tickets if asked | — (inline) |
| `/research` | Research a question against primary sources in the background; save cited findings | background subagent |

`/spec`, `/implement-spec`, `/grill`, `/wayfinder`, `/prototype`, `/architecture`, `/record-audit`, `/ticket`, `/retro`, and `/skill-builder` are skills too, invoked the same way, but you may also load them when the work matches.

## Workflows

| Goal | Suggested flow |
|---|---|
| Ambiguous feature or cross-cutting change | `/spec` → the implementation skill for the domain → `/code-review` or `/security` as needed → `/test` → `/commit` |
| Effort too big to hold in one session | `/wayfinder` to chart the map → `/wayfinder` once per session to work the frontier, or `/wayfinder-loop` to run those sessions back to back → `/spec` → the implementation skill for the domain → `/commit` |
| Stress-testing a plan or sharpening domain language | `/grill` → the implementation skill for the domain → `/commit` |
| Multi-task spec built in one run | `/spec` → `/spec-council` if risky → `/implement-spec` → `/test` → `/commit` |
| Turning a spec into tracker tickets | `/spec` → `/ticket` |
| Exploring a design before committing to it | `/prototype` → `/spec` if needed → the implementation skill for the domain → `/commit` |
| Improving codebase architecture or testability | `/zoom-out` (orient first) → `/architecture` → the implementation skill for the domain → `/test` → `/commit` |
| Straightforward backend work | `/backend-engineer` → `/test` → `/code-review` → `/commit` |
| Database-heavy change | `/database-specialist` → `/test` if applicable → `/code-review` → `/commit` |
| Frontend implementation | `/frontend` → `/frontend-polish` if needed → `/test` → `/code-review` → `/commit` |
| Frontend critique before coding | `/frontend-audit` or `/frontend-critique` → `/frontend` or `/frontend-polish` → `/test` → `/code-review` |
| Reviewing a change before merge | `/full-review` → the implementation skill for the domain to fix findings → `/commit` |
| Reviewing a PR across model providers | `/council-review <n>` → `gh pr checkout <n>` → the implementation skill for the domain to fix findings → `/commit` |
| Landing a PR | `/council` before opening it if the change is risky → open the PR → `/babysit` |
| Returning to a stale PR or branch | `/catch-up` → the implementation skill for the domain if it continues → `/commit` |
| Bug investigation | `/debugger` → specialist follow-up if needed → `/test` → `/code-review` → `/commit` |
| Reviewing a PR that adds contract surface (API fields, claims, schema, events) | `/design-review <n>` → `gh pr checkout <n>` → `/code-review <base>` |
| A project whose design record is spiraling | `/record-audit` → `/spec` or the implementation skill for any code work → `/commit` |
| Security-sensitive change | `/spec` or the implementation skill → `/code-review` + `/security` → `/test` → `/commit` |
| Documentation update | `/docs` → `/code-review` if the doc change affects technical accuracy significantly → `/commit` |
| Skill or agent changes | `/skill-review` → `/skill-builder` → `/skill-review` → `/commit` |
| Eval failures → fixes | `scripts/run-evals.py --findings <file>` → `/eval-triage <file>` → `/skill-builder` per brief section → `scripts/run-evals.py --only <glob>` → `/commit` |
| Release preparation | `/code-review` or `/test` as needed → `/release` |
| A session went sideways | `/retro` in that session → apply the picks → `/commit` |

## General Guidelines

- When reporting information to me, be extremely concise and sacrifice grammar for the sake of concision, except in text I ask for that someone else will read, such as a PR description, review comment, issue, or an explanation or summary I will pass on. Write that for a smart reader who wasn't there: the effect on them before the mechanism, plain paragraphs of full sentences, no bold, headers, or `Label:` lead-ins unless a skill's template sets them (a ticket's section labels), and no terms coined during the session.
- T3 Code hides every assistant message of a turn except the last one behind a "Worked for …" row once the turn settles, so any text written before a tool call disappears when the turn ends. Do the work first, then answer: keep text before a tool call to a one-line heads-up, never end a turn with tool calls followed by a bare "Done", and make the final message of every turn the complete, self-contained answer — findings, decisions, and questions included, with no reference back to text written earlier in the turn. Concise still means complete. Ask questions only in the final message, then stop and wait for the reply.
- Read project config and nearby code before changing anything. If `CONTEXT.md` exists at the repo root (or `CONTEXT-MAP.md` for multi-context repos), read it too — it defines the canonical domain language for that project and takes precedence over general terminology.
- For ambiguous or cross-cutting work, recommend `/spec` first.
- For implementation work, load `coding-guardrails` plus the domain skill: `backend-patterns` for application code, `database-patterns` when schema, SQL, migrations, indexes, or transaction behavior are the real concern.
- Load `git-conventions` before creating a branch, not just before committing: it says where a branch starts.
- Use the GitHub CLI (`gh`) for GitHub-hosted tasks.
- Write US English in code, comments, docs, and commits, unless the project already uses another locale.
- Describe a repo's layout in docs by what each directory owns and where new work goes, never as a file tree or directory listing: a reader or agent gets those from `ls`, and they go stale on the next rename. A layout the reader must create is the one exception.
- Keep commit messages and PR descriptions to short summaries: a subject line, plus a few lines of why when the subject alone does not carry it. Describe only what the change contains — no TODO lists, follow-up work, or tool or session attribution of any kind (a "Generated with" line, a model's co-author trailer, a session link), including from subagents. A human contributor's `Co-authored-by` trailer is credit, not attribution, and stays.
- Never read `.env` files or other secret-bearing files, by any method. `.env.example` is the exception — it holds placeholder values and may be read and edited (never put real secrets in it).
