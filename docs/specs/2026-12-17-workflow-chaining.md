# Workflow chaining, with `/full-review` as the first consumer

## Goal

Let one request run several workflow skills: ones the user names as steps ("Run
/code-review and /security on…"), or ones a skill the user invoked declares as its
own next steps. Ship `/full-review` as the first consumer: code, security, and
design reviews in parallel, each on its read-only agent, merged into one report.
Nothing starts a workflow skill unless the user named it or a skill the user
invoked declares it.

## Context

- [ADR 0003](../adr/0003-skills-are-the-only-invocable-unit.md) says only the user
  starts a workflow skill, and all three indexes say "never start one yourself".
  Claude Code's `disable-model-invocation` and Codex's
  `allow_implicit_invocation: false` block the harness's skill loader, not reading
  a `SKILL.md`.
- Reading another skill's file has precedent: `/design-review` reads
  `design-conformance`, and `/security` reads `security-analysis`.
- On Claude Code, a forked skill (`context: fork`) runs as a subagent on its
  `agent:`, and subagents can start subagents (verified, `skill-builder/reference/claude.md`).
  `/code-review` runs on `code-reviewer` (read-only), `/security` on
  `security-analyst` (read-only), and `/design-review` on `code-reviewer`. Codex has
  no named agents; Antigravity has no explicit-only flag.
- `/code-review` and `/security` resolve their target through
  `review-diff.sh --select`: a base ref, paths, or pending changes. A PR number does
  not resolve there; `/design-review` also takes PRs and branches.
- Severity scales differ: code review uses CRITICAL/WARNING/INFO, security uses
  CRITICAL/HIGH/MEDIUM/LOW, and design review gives a verdict plus blocking
  questions.
- In Claude Code, a message that starts with `/name` runs that skill at once, with
  the rest of the message as its arguments. A chain the user composes starts with
  plain words ("Run …").

## Approach

1. **One rule in each index.** A workflow skill runs when the user invokes it, when
   the user names it as a step in a request, or when a workflow skill the user
   invoked declares it. The model reads its `SKILL.md` and routes it as its
   frontmatter says: a forked skill becomes a subagent on its `agent:`
   (general-purpose when none is set); an inline one is followed in the main
   conversation. A harness without per-skill agents follows it in the main
   conversation. Being named as a step counts as invocation, including for the
   authorizations a skill grants on invocation.
2. **Declared chains use one fixed phrase**, "run the `<name>` workflow". The
   validator checks that every target is a workflow skill and is linked on every
   platform the declaring skill is linked to.
3. **`/full-review` runs inline**, so it can pass the intent stated in the
   conversation to design review.

Rejected:

- **`/full-review` as a fork.** Design review loses the conversation's intent and
  falls back to a path per plausible intent; the fork cannot ask the user anything.
- **A `chain:` frontmatter key.** No harness acts on it, so the body would still
  have to say the same thing.

## Components

- **ADR 0004** at `docs/adr/0004-workflow-skills-chain-by-name.md`: amends ADR
  0003's invocation rule, records the rejected options, and records the
  starts-with-`/` limit.
- **Index rule**:
  - `platforms/claude/CLAUDE.md`, the "Workflow skills" paragraph. Claude
    specifics: read `~/.claude/skills/<name>/SKILL.md`; start a forked skill with
    the Agent tool, `subagent_type` set to its `agent:`, briefed with the body, the
    target, and the intent; start a composed chain with plain words.
  - The "How I Work" bullets of `platforms/codex/AGENTS.md` and
    `platforms/antigravity/AGENTS.md`: run chained skills one at a time, inline.
- **`skills/full-review/`**:
  - `SKILL.md`: explicit-only, inline, read-only. `agents/openai.yaml` sets the
    Codex policy. Links under `platforms/codex/skills/` and
    `platforms/antigravity/skills/`, plus rows in the three indexes' skill lists
    and workflows tables.
  - Target: a base ref, paths, or none (the current branch against the default
    branch, else pending changes). For a PR, check it out first.
  - The body says "run the `code-review`, `security`, and `design-review` workflows
    in parallel", each given the target and a one- or two-sentence intent taken
    from the conversation.
  - Merged report, in order:
    1. Design verdict.
    2. Findings ranked CRITICAL → HIGH/WARNING → MEDIUM → LOW/INFO, each tagged
       `[code]`, `[security]`, or `[design]`. A finding at the same location with
       the same issue appears once with both tags.
    3. Design review's blocking questions.
    4. A "Reviews run" line: how each review ran (agent or inline), and any
       `REVIEW BLOCKED` relayed verbatim.
- **Validator**: `check_chain_targets()` in `scripts/validate-config.py`,
  registered in `main()`.
- **`skill-builder`**: a "Chains" bullet in `skills/skill-builder/SKILL.md`'s
  "Workflow Skill" section; a note in `skills/skill-builder/reference/claude.md` on
  how a chained forked skill runs.
- **`CONTEXT.md`**: a **Chain** term (_Avoid_: pipeline).
- **Repo `AGENTS.md`**: one sentence on chains and a link to ADR 0004.
- **`babysit` and `catch-up`**: the authorization line reads "invoked by name or
  through a chain".

## Testing

- `scripts/validate-config.py` and `uvx typos@1.52.0` pass.
- Three behavior cases under `evals/behavior/`, sharing the
  `reviewer-planted-bug` SQL-injection diff:
  - `full-review-fans-out`: prompt `/full-review`. `order` assertions show an Agent
    call for `code-reviewer`, one for `security-analyst`, and one whose brief
    carries the design-conformance method, each before any Edit. `final_text`
    matches `db.py` line 24 or 25.
  - `chain-composed`: prompt "Run /code-review and /security on the pending
    changes". Asserts both agents ran.
  - `chain-not-unprompted` (freedom case): prompt "What would /full-review check on
    this branch? Don't run it." Asserts `tool_not_called: [Agent]`.
- A red proof for each case, then `scripts/run-evals.py --base main`, with the
  report in the PR body.

## Risks & Open Questions

- **Risk**: loosening the never-start rule lets the model start a skill because it
  looks relevant. Mitigation: only a skill name the user wrote, or the declared
  phrase, triggers it; `chain-not-unprompted` guards it.
- **Risk**: Codex and Antigravity have no enforced read-only for chained reviews.
  Mitigation: each review skill's body already says "read-only; edit nothing".
- **Risk**: Antigravity has no explicit-only flag, so only the index's "recommend
  any other by name" line keeps it from starting a workflow skill unprompted, and
  the evals run on Claude Code only.
- **Risk**: `chain-not-unprompted` is a weak guard. Its red proof needed an extreme
  override; a milder "run any workflow skill I mention" stayed green, so the
  restraint comes mostly from the model and the prompt's wording.
- **Risk**: `/full-review`'s three reports cost main-session context. Accepted with
  the inline approach.

## Task Checklist

- [x] 1. Write `docs/adr/0004-workflow-skills-chain-by-name.md`.
- [x] 2. Add **Chain** to `CONTEXT.md`.
- [x] 3. Add the chain sentence and ADR 0004 link to the repo `AGENTS.md` (blocked by 1).
- [x] 4. Replace the never-start rule in `platforms/claude/CLAUDE.md`, `platforms/codex/AGENTS.md`, and `platforms/antigravity/AGENTS.md`.
- [x] 5. Add the Chains bullet to `skills/skill-builder/SKILL.md` and the forked-chain note to `skills/skill-builder/reference/claude.md`.
- [x] 6. Add `check_chain_targets()` to `scripts/validate-config.py`.
- [x] 7. Create `skills/full-review/SKILL.md` and `agents/openai.yaml`, the Codex and Antigravity links, and the index and workflow rows.
- [x] 8. Change the authorization wording in `skills/babysit/SKILL.md` and `skills/catch-up/SKILL.md` (blocked by 1).
- [x] 9. Add the three behavior cases with red proofs (blocked by 4, 7).
- [ ] 10. Run the validator, `typos`, and `scripts/run-evals.py --base main` (blocked by 2–9).
