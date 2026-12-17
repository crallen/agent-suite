# Workflow skills chain by name

[ADR 0003](0003-skills-are-the-only-invocable-unit.md) made workflow skills
explicit-only, and each index read that as "never start one yourself". That rule
blocks one request from running several workflows, such as a code review and a
security review together, and it blocks a skill from running others as its steps.
The explicit-only flags block the harness's skill loader, not reading a
`SKILL.md`. So a workflow skill now runs in three cases: the user invokes it, the
user names it as a step in a request, or a workflow skill the user invoked
declares it with the fixed phrase "run the `<name>` workflow". The model reads
that skill's `SKILL.md` and routes it as its frontmatter says. On Claude Code, a
forked skill becomes a subagent on its `agent:`, general-purpose when none is set,
and an inline skill is followed in the main conversation. A harness without
per-skill agents follows every chained skill in the main conversation. Being named
as a step, or declared by a skill the user invoked, counts as invocation,
including for authorizations a skill grants on invocation. Nothing else starts a workflow skill, so a skill that merely looks
relevant is still only recommended. This replaces ADR 0003's rule that only the
user starts a workflow skill; the rest of that ADR stands.

## Considered Options

- **A `chain:` frontmatter key.** No harness acts on it, so the body would still
  have to say the same thing.
- **Forked chaining skills.** A fork loses the conversation's intent and cannot ask
  the user anything, so a design review inside it falls back to a path per
  plausible intent. A chaining skill that passes intent on runs inline.

## Consequences

In Claude Code, a message that starts with `/name` runs that skill at once, with
the rest of the message as its arguments. A chain the user composes therefore
starts with plain words ("Run /code-review and /security on…"). On Codex and
Antigravity, nothing enforces read-only for a chained review; it relies on the
review skill's body. The validator checks that every declared target is a
workflow skill linked on every platform the declaring skill is linked to.
