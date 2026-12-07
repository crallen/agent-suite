# Skills are the only invocable unit

Claude Code merged commands into skills, Codex reaches a skill by `$name`, and
Antigravity retired its workflows in favor of `/name` skills, so a command is now a
Claude-only copy of something every harness can already invoke. We moved each
Claude command into `skills/` under the command's name. A workflow that only
wrapped one method skill is folded into it and renamed. The rest are thin
**workflow skills**: explicit-only through `disable-model-invocation: true` on
Claude and `policy.allow_implicit_invocation: false` in `agents/openai.yaml` on
Codex, with `context:` and `agent:` frontmatter that only Claude reads. Bodies stay
harness-neutral, so a `!` injection line becomes a first step and an agent name
lives in frontmatter, never in prose. This replaces the parts of ADRs 0001 and
0002 that route work through commands; their agent rules stand.

## Considered Options

- **Keep commands, Claude only.** Codex and Antigravity users then reach workflows
  through method skills alone, and the command set cannot be shared.
- **A skill set per harness.** Full-strength Claude bodies, at the cost of the drift
  the symlinked tree exists to prevent.

## Consequences

Antigravity has no explicit-only flag, so every workflow skill shared with it costs
its description on every turn; those descriptions stay short. A workflow whose
point is Claude-only machinery, such as `eval-triage`, is not linked to the other
platforms.
