# Skills as the invocable unit

## Goal

Make skills the only invocable unit on every harness and retire OpenCode. Each
Claude command becomes a skill named after the command, so `/spec` in Claude,
`$spec` in Codex, and `/spec` in Antigravity reach the same file, and
`platforms/claude/commands/` disappears.

## Context

- Claude has 31 commands. Skills now support every key they use
  (`disable-model-invocation`, `context: fork`, `agent:`, `argument-hint`), and
  the roadmap's item 9 already planned the move for Claude alone.
- Codex invokes skills as `$name`; `agents/openai.yaml` with
  `policy.allow_implicit_invocation: false` makes a skill explicit-only.
- Antigravity invokes skills as `/name`, tolerates unknown frontmatter keys, and
  has no explicit-only flag. Its workflows stopped working as slash commands on
  2026-11-01.
- The validator already rejects `$ARGUMENTS` and bare `!` lines in `SKILL.md`,
  which forces neutral bodies.
- The "Commands are not skills" section of `AGENTS.md` and the command parts of
  ADRs 0001 and 0002 no longer hold.

## Approach

1. **Retire OpenCode first**, in its own suite and dotfiles branches, so the
   migration only has to handle three harnesses.
2. **One shared `skills/<command-name>/` per workflow.** The body is
   harness-neutral, Claude-only behavior goes in frontmatter (which the other
   harnesses ignore), and Codex's explicit-only policy goes in
   `agents/openai.yaml`.
3. **Fold the 1:1 pairs** where the command is an inline wrapper: rename the
   method skill to the command name, merge in the wrapper's lines, and keep the
   skill model-invocable.
4. **Thin explicit-only skills** for commands that fork, route to an agent, or
   take an action.

Rejected:

- **Per-harness skill sets.** They bring drift back.
- **A Claude-only overlay for agent-routed commands.** It adds a second mechanism.
- **Project-local suite-dev skills.** An explicit-only skill already costs nothing
  in Claude's context, and leaving a skill unlinked costs nothing on the other
  harnesses.

## Components

**Folded** (renamed, model-invocable, shared like today):

| New | From |
|---|---|
| `grill` | `grill-methodology` |
| `wayfinder` | `wayfinder-methodology` |
| `prototype` | `prototype-methodology` |
| `retro` | `retro-methodology` |
| `spec` | `spec-writing` |
| `implement-spec` | `spec-implementation` |
| `ticket` | `ticket-writing` |
| `record-audit` | `design-audit` |
| `architecture` | `architecture-review` |
| `skill-builder` | `agent-authoring` + `/agent-builder` |

**Thin, explicit-only.** These 19 are shared with Codex and Antigravity:
`code-review`, `security`, `design-review`, `test`, `debugger`, `docs`, `commit`,
`ship`, `release`, `backend-engineer`, `database-specialist`, `frontend`,
`frontend-audit`, `frontend-critique`, `frontend-polish`, `handoff`, `research`,
`zoom-out`, `skill-review`.

**Claude-only, explicit-only:** `eval-triage`.

**Retired:** `/full-review`. A review run across a matrix of models gets its own
spec later.

**Agent rename:** `agent-reviewer` becomes `skill-reviewer`, which preloads
`skill-builder` and `skill-design`.

**Neutral body rules:**

- A `!` line becomes a first step, such as "run `git status --short` first".
- Drop `$ARGUMENTS`; Claude appends the arguments when there is no placeholder.
- Name a script by its skill, such as "`scripts/review-diff.sh` in the
  `code-review-checklist` skill's directory".
- An agent is named in frontmatter only; the body states the constraint, such as
  "read-only; edit nothing".
- Point at a browser as "the browser tool this session has (Playwright MCP, T3
  preview)".
- Keep a thin skill's description under about 20 words, since Antigravity carries
  it every turn.

**New record:**

- ADR 0003, "Skills are the only invocable unit".
- `CONTEXT.md` gains **Workflow skill** and **Method skill**.
- `skill-builder/reference/codex.md` documents the `openai.yaml` policy.

## Testing

- `scripts/validate-config.py`, `scripts/test_evals.py`, and `uvx typos` pass on
  every commit.
- `scripts/run-evals.py --base main` shows no REGRESSION. Routing cases
  retargeted to new names read FIXED against base; that is expected.
- Smoke tests:
  - Claude: `/spec` runs inline, and `/code-review` forks on `code-reviewer`.
  - Codex: `$commit` works, and "commit this" does not load `commit`
    implicitly.
  - Antigravity: `/debugger` loads.
- In dotfiles, `make check` passes and leaves no stale `~/.claude/commands` or
  `~/.config/opencode` links.

## Risks & Open Questions

- **Risk**: A thin forked skill running on a restricted agent may not find a
  sibling skill's script without a `~/.claude` path. The behavior cases
  `reviewer-planted-bug` and `design-review-moved-base` cover this. If they fail,
  fall back to `${CLAUDE_SKILL_DIR}` if it can reach across skills.
- **Risk**: Losing the `!` preload adds a tool call, which can break an
  `order: first` assertion. Check every behavior case whose prompt is a
  `/command`.
- **Risk**: Claude might not append arguments to a skill with no placeholder.
  Verify on the first thin skill before converting the rest.
- **Risk**: Renames break muscle memory (`$spec-writing`, `/agent-builder`).
  Accepted, with no aliases.
- **Risk**: Antigravity carries about 19 short descriptions every turn. Accepted;
  revisit if it ships an explicit-only flag.

## Task Checklist

**Suite branch `chore/retire-opencode`**

- [x] 1. In one commit:
  - Delete `platforms/opencode/` and `skills/agent-authoring/reference/opencode.md`,
    and drop the OpenCode pointer from `skills/agent-authoring/SKILL.md`.
  - Strip from `scripts/validate-config.py`: `OPENCODE`, the `O_*` inventories,
    the opencode frontmatter key sets, the hex-color check, the opencode index
    and phase-count checks, and `check_index_description_parity`.
- [x] 2. Update `AGENTS.md`, `README.md`, and `CONTEXT.md` to name three
  harnesses. (blocked by 1)

**Dotfiles branch `chore/retire-opencode`**

- [ ] 3. Unstow and remove the `opencode` package, then bump the pointer
  (blocked by 2 merged):
  - Run `stow -D opencode` and delete `opencode/`.
  - Drop it from `ALL` and `SUITE_PKGS` in `Makefile` and from `scripts/links.py`.
  - Remove its `README.md` sections, its `CLAUDE.md` table rows, and
    `~/.opencode/bin` from `zsh/.zshrc`.

**Suite branch `feat/skills-invocable`**

- [ ] 4. Write ADR 0003, rewrite the "Commands are not skills" section of
  `AGENTS.md`, and add the two terms to `CONTEXT.md`. (blocked by 2 merged)
- [ ] 4b. Teach `scripts/validate-config.py` the transition, so tasks 5–7 commit
  green (blocked by 4):
  - Allow `argument-hint`, `disable-model-invocation`, `context`, and `agent` as
    skill keys, and check that a skill's `agent:` resolves to a Claude agent.
  - Resolve a `/name` token in an index to a skill or a command.
- [ ] 5. Fold the nine pairs, one commit each (blocked by 4b):
  - `git mv` the directory and set `name:`.
  - Merge in the wrapper's mode logic and scope line.
  - Delete the command file, and update its platform links and index rows in the
    same commit.
  - Fix references across `skills/`: `coding-guardrails`,
    `debugging-methodology`, `frontend-patterns`, `skill-design`, and the
    references of `architecture-review` and `design-audit`.
- [ ] 6. Build `skill-builder` and its reviewer, updating links and index rows
  in the same commits (blocked by 4b):
  - Create `skill-builder` from `agent-authoring` plus `/agent-builder`: drop the
    command artifact type, document workflow-skill frontmatter, and add
    `reference/codex.md`.
  - Rename `platforms/claude/agents/agent-reviewer.md` to `skill-reviewer.md` and
    update its preloads.
  - Add the thin skill `skill-review`.
- [ ] 7. Convert the 19 thin skills and `eval-triage` from their command files,
  following the neutral body rules, each commit updating its own links and
  index rows (blocked by 4b):
  - Give each shared one an `agents/openai.yaml` with the policy set to false.
  - Delete `platforms/claude/commands/full-review.md`.
  - Verify argument passing on the first skill before converting the rest.
- [ ] 8. Delete the emptied `platforms/claude/commands/`, and confirm every
  shared skill has its links under `platforms/codex/skills/` and
  `platforms/antigravity/skills/`, with `eval-triage` unlinked.
  (blocked by 5, 6, 7)
- [ ] 9. Restructure the indexes around the new skills (blocked by 8):
  - In `platforms/claude/CLAUDE.md`, replace the Commands section with Workflow
    skills and update the routing text.
  - Update the skills table and workflow rows in `platforms/codex/AGENTS.md`.
  - Update the workflows table in `platforms/antigravity/AGENTS.md`.
- [ ] 10. Update `scripts/validate-config.py` (blocked by 8):
  - Drop `C_COMMANDS`, `check_command_agent_refs`, and `check_command_invocation`.
  - Add `check_explicit_only`: a skill with `disable-model-invocation: true` and
    a Codex link has its `openai.yaml` policy set to false, and the reverse.
  - Resolve `/name` tokens in the indexes to skills only.
- [ ] 11. In `scripts/run-evals.py`, drop `"commands"` from the link loop. Retarget
  renamed skills in `evals/routing.yaml`, then run `scripts/test_evals.py`.
  (blocked by 5, 6)
- [ ] 12. Update every mention of commands in `README.md`, `AGENTS.md`,
  `docs/roadmap.md` item 9, and `scripts/doctor-audit.sh`. Run the full evals
  and put the report in the PR body. (blocked by 9, 10, 11)

**Dotfiles branch `feat/skills-invocable`**

- [ ] 13. Drop the `claude/.claude/commands` link from `scripts/links.py`, run
  `make relink`, update the `CLAUDE.md` and `README.md` tables, and bump the
  pointer. (blocked by 12 merged)
