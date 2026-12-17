# Claude Code Reference

Frontmatter, permissions, and routing for Claude Code artifacts. Paths are relative
to `~/.claude/`; in this repo that maps to `platforms/claude/` for agents and to
`skills/` for skills.

## Agent Frontmatter

```yaml
---
name: kebab-case-name
description: When Claude should delegate to this subagent.
tools: Read, Glob, Grep, Bash
disallowedTools: Write, Edit, NotebookEdit
skills:
  - relevant-skill
memory: local
color: red
---
```

| Key | Description |
|---|---|
| `name` | Required; must match the filename here. |
| `description` | Required. Appears in the agent listing and drives auto-routing. |
| `tools` | Allowlist. Excludes everything unlisted, including `Skill`, so a read-only agent cannot load skills at runtime: preload them via `skills:`. |
| `disallowedTools` | Denylist applied before `tools` is resolved. |
| `skills` | Preloaded whole at startup. Cannot include a workflow skill (`disable-model-invocation: true`). |
| `model` | `sonnet`, `opus`, `haiku`, `fable`, a full ID, or `inherit` (default). Suite convention: omit, so the session model applies; pin only for deliberate cost routing. |
| `color` | One of `red`, `blue`, `green`, `yellow`, `purple`, `orange`, `pink`, `cyan`. Hex is rejected. Unique across the roster while it fits; the validator downgrades to a warning once it cannot. |
| `memory` | `user`, `project`, or `local`. `local` resolves from the working directory, so run agents from the repo root; `.claude/` is gitignored here for that reason. Read, Write, and Edit are documented as auto-enabled for the memory directory, but some harness builds withhold Write, so bodies say to fall back to Bash. |
| `mcpServers` | Names of configured servers, or inline definitions scoped to this agent. An inline definition keeps the server's tools out of the main conversation. |
| `permissionMode`, `maxTurns`, `hooks`, `effort`, `background`, `isolation`, `omitClaudeMd`, `initialPrompt` | Available; none used in this suite today. |
| `experimental.cacheTtl` | `5m` or `1h` for the subagent's prompt cache. Left at the default here: a one-hour write costs 2x base input versus 1.25x, and only pays off when the same agent is spawned again within the hour. |

Agents are loaded at session start; edits on disk need a new session.

### Permission patterns

Full access (implementation): omit `tools:` and `disallowedTools:`; preload the
always-needed skills. Read-only (analysis): `tools: Read, Glob, Grep, Bash` plus
`disallowedTools: Write, Edit, NotebookEdit`, and the body states that it does not
modify files, since Bash can still redirect and delete.

## Skill Frontmatter

A method skill:

```yaml
---
name: skill-directory-name
description: What the skill covers and when to load it.
argument-hint: [optional, when the skill takes an argument]
---
```

`description` drives the listing and auto-routing; put the trigger first, since the
listing truncates.

A workflow skill adds the keys that make it explicit-only and route it:

```yaml
---
name: skill-review
description: Review the suite's skills and agents for correctness and consistency.
argument-hint: [artifacts to focus on (optional)]
disable-model-invocation: true
context: fork
agent: skill-reviewer
---
```

| Key | Description |
|---|---|
| `disable-model-invocation` | `true` hides the skill from the model: it leaves the listing, the Skill tool cannot load it, and no agent can preload it. The user reaches it as `/name`. The other harnesses ignore the key; Codex reads `agents/openai.yaml` instead. |
| `context` | `fork` runs the skill in a subagent with no conversation history. |
| `agent` | The agent the fork runs on. Without `context: fork` it does nothing and the skill runs inline. |
| `argument-hint` | Shown in the `/` menu after the name. |

Avoid shadowing a bundled skill's name; check the `/` menu. `/code-review` is
claimed on purpose and lists above the bundled one.

### Arguments

Claude Code substitutes `$ARGUMENTS` (and `$0`, `$1` by position) wherever the
body carries one, and appends the invocation arguments to the end of the body when
it carries none (verified 2026-12-07). Skills here carry none: a placeholder would
be erased on every harness that substitutes and read as a literal on the rest, and
the validator rejects one in `SKILL.md`.

### Routing

| Shape | When | Effect |
|---|---|---|
| `context: fork` + `agent: name` | Self-contained analysis: review, audit, security | Runs in the background on that agent, with no conversation history and no way to ask the user. The body's first step gathers the state it needs, such as running a script that resolves the review target. |
| `context: fork`, no `agent:` | Self-contained work carried by a skill (`/backend-engineer`, `/database-specialist`, `/debugger`, `/docs`, `/test`), or a fork that orchestrates subagents (nesting verified working) | Same fork, on a general-purpose agent that loads the skills the body names. The request must carry everything: pass the spec path or review findings as arguments. |
| Neither | Dialogue-driven workflows, inline skill work, and work that needs conversation context | Runs in the main conversation with the skills the body loads. |

The body never names the agent: Claude reads it from frontmatter, and the other
harnesses have no such agent. State the constraint it enforces instead, such as
"read-only; edit nothing".

A chained skill keeps its own routing, since explicit-only blocks the skill
loader, not reading the file. The model reads its `SKILL.md`; a forked one starts
with the Agent tool, `subagent_type` set to its `agent:` (general-purpose when
none), briefed with the body, the target, and the intent. An inline one is
followed in the main conversation.

A command's `` !`command` `` injection has no neutral equivalent, so a workflow
skill opens with a first step that runs the command.

## Index

`platforms/claude/CLAUDE.md` lists the explicit-only workflow skills, which the
harness hides from the model, so the index is the only place the model learns
they exist and can recommend them; the validator fails a workflow skill it does
not mention. The harness injects the method-skill and agent listings from
frontmatter, so a new method skill or agent needs nothing there.
