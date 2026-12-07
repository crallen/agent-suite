# Antigravity Reference

Discovery layout, frontmatter, and index rules for Antigravity (CLI, ACP, App, and IDE
extensions). Global customizations live under `~/.gemini/config/`; in this repo that maps
to `platforms/antigravity/` for the index and shared skill symlinks.

## Discovery Layout

| Customization | Global path under `~/.gemini/config/` | Workspace path under `.agents/` |
|---|---|---|
| Global or directory rule | `AGENTS.md` or `GEMINI.md` | repo-root `AGENTS.md` / `GEMINI.md` or `.agents/AGENTS.md` |
| Modular rules | `rules/*.md` | `rules/*.md` |
| Skills | `skills/<name>/SKILL.md` | `skills/<name>/SKILL.md` |
| Custom subagents | `agents/<name>.md` or `agents/<name>/agent.md` | `agents/<name>.md` or `agents/<name>/agent.md` |
| Hooks | `hooks.json` | `hooks.json` |
| MCP servers | `mcp_config.json` | `mcp_config.json` |

Each folder is scanned one level deep. Standalone `AGENTS.md` and `GEMINI.md` files take
no frontmatter and are always active (capped at 24 KB per file, sharing a 20,000-token
aggregate rules budget). Files in `rules/*.md` require YAML frontmatter with
`trigger: always_on | model_decision | glob | manual`.

## Skill Frontmatter

```yaml
---
name: skill-directory-name
description: What the skill covers and when to load it.
---
```

Antigravity injects every discovered skill's name, path, and description on every turn
and reads `SKILL.md` on demand when the description matches or the user invokes
`/skill-name`. `name` defaults to the directory name when omitted; this suite always sets
it to match the directory so one file serves every harness. Extra keys used by other
harnesses (such as `argument-hint` and `disable-model-invocation`) are tolerated and
ignored.

Antigravity has no explicit-only flag, so a workflow skill linked here is listed, and
model-invocable, like any other. Its description is carried on every turn, which is
why a workflow skill's description stays under about 20 words.

## Custom Subagents

Antigravity ships built-in `research` (read-only), `self`, and `browser` subagents. This
suite does not ship custom Antigravity subagents today — following ADR 0002, an agent
earns its slot only for an exercised harness-enforced capability. When a custom subagent
is justified, it uses YAML frontmatter with `name`, `description`, `tools` (array of exact
tool names), `mainAgent`, `subagent`, `model` (`inherit`, `flash`, or `pro`),
`commandExecutionPolicy` (`off`, `auto`, `eager`, or `sandbox`), `mcpServers`, `skills`,
and `plugins`.

## Hooks

Global hooks live at `~/.gemini/config/hooks.json` (in this repo,
`platforms/antigravity/hooks.json` with its handler script under
`platforms/antigravity/hooks/`). Antigravity runs hook commands with the directory
containing `hooks.json` as the working directory and passes a camelCase JSON payload on
stdin (`toolCall.name`, `toolCall.args`, `cwd`). `PostToolUse` expects `{}` and cannot
feed feedback back to the model, so guards run on `PreToolUse` and write empty stdout
to let normal permission handling proceed or `{"decision": "deny", "reason": "..."}` to
block (returning `{}` without a `decision` key is treated as a denial).

## Index

`platforms/antigravity/AGENTS.md` omits a Skills table because Antigravity injects the
skill listing from frontmatter on every turn. It carries how the harness works, the
workflows table, and the general guidelines.
