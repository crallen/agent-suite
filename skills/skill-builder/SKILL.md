---
name: skill-builder
description: Create or modify a skill or an agent — conventions, body templates, workflow-skill frontmatter, per-harness references, and the validation checklist. Load when adding or changing either artifact.
argument-hint: [what to create or change]
---

# Skill Builder

Create or modify the two artifact types this suite ships, skills and agents, and
check the result against the per-harness schemas behind them.

## Steps

1. **Take inventory.** List the existing agents and skills first, from the
   harness's agent directory and skill directory, so a new artifact does not
   duplicate or shadow one that exists.
2. **Load the design rules.** Load `skill-design` for the content of a skill
   (predictability, information hierarchy, leading words, disclosure, failure
   modes); this skill covers mechanics.
3. **Read the harness reference** for every harness the artifact reaches:
   `skill-builder/reference/claude.md` for Claude Code,
   `skill-builder/reference/codex.md` for Codex, and
   `skill-builder/reference/antigravity.md` for Antigravity.
4. **Make the change** using the conventions below.
5. **Validate.** Work the checklist at the end; done means the validator passes
   and every box holds.

## The Artifacts

| Artifact | Lives at | Identifier | Reached by |
|---|---|---|---|
| Skill | `skills/<name>/SKILL.md`, shared by every harness | directory name, matching `name:` | the user naming it, the model matching its description, or an agent preloading it |
| Agent | the harness's agent directory, one file each | filename without `.md`, as `@name` | delegation, routing, `@mention`, or a workflow skill's frontmatter |

A skill is one of two kinds:

- A **method skill** carries a method, house rules, or a report format. The model
  loads it when its description matches the work, and an agent may preload it.
  Its description sits in context every turn, so prune it hard.
- A **workflow skill** is a task the user invokes by name, `/name` or `$name`.
  It is explicit-only on every harness that can enforce it, so it costs no
  context there, and it cannot be preloaded. Name it after the action. Keep its
  description under about 20 words, since a harness with no explicit-only flag
  carries it every turn.

A workflow that only wraps one method skill is that skill under the workflow's
name, left model-invocable: fold the wrapper's lines into it rather than shipping
both.

Skills are harness-neutral by rule: no tool names, invocation syntax, or
machinery specific to one harness in the body. Every skill carries `name:`
matching its directory, which is what lets one file serve all three harnesses.
Frontmatter may carry keys one harness reads and the others ignore; anything that
cannot be said neutrally belongs in a platform's index or in this skill's
references.

An agent earns its slot by a capability instructions cannot express: a tool
restriction the harness enforces, an MCP server, persistent memory, or a model pin.
A definition that only carries a persona and preloads a skill is a workflow skill,
not an agent.

## Workflow Skill

A workflow skill's frontmatter carries the harness behavior and its body stays
neutral. The Claude Code keys (`disable-model-invocation`, `context`, `agent`,
`argument-hint`) are ignored elsewhere; Codex reads its explicit-only policy from
`agents/openai.yaml` beside `SKILL.md`. The references hold the exact shapes.

The body is a short task prompt, most fitting in 5–20 lines:

- **Arguments are appended, not placed.** Leave the argument placeholder out of
  `SKILL.md`; a harness that substitutes it erases the token, and Claude Code
  appends the invocation arguments when the body has none. Refer to them in
  words: "the target named in the request".
- **Gathered state is a first step.** Where a command once injected shell output,
  the skill opens with the step that gathers it: "run `git status --short`
  first".
- **Agents live in frontmatter.** The body states the constraint the agent
  enforces, such as "read-only; edit nothing", never the agent's name.
- **Scripts are named by their skill**: "`scripts/review-diff.sh` in the
  `code-review-checklist` skill's directory".
- **Chains use one fixed phrase**: "run the `<name>` workflow". The target must
  be a workflow skill linked on every platform the declaring skill is linked to;
  the validator checks both. A chained skill routes by its own frontmatter.

## Agent Body

Keep the body to a concise workflow, roughly 15–40 lines. Detailed procedural
knowledge belongs in a skill the agent preloads or loads, not inline; the body is
read on every run.

```markdown
One sentence naming the agent's focus.

## How You Work

1. **Step one** - The first phase.
2. **Step two** - Name the skills that carry the method and what each provides.
3. **Step three** - The core work.
4. **Step four** - Verification, output, or handoff.

## Output Format (analysis agents only)

The report shape, or a pointer to the skill that owns it.

## Guidelines

- Standing rules that no step above and no loaded skill already states.
```

A Guidelines bullet that restates a step or a skill's rule is duplication, not
emphasis. A read-only agent's body states the restraint in words as well, because
a shell can still write files.

## Method Skill Body

Method skills are reference documents, not personas. Open with a single H1 and a
one- or two-sentence intro that says what the skill covers and when to load it,
then headed sections of rules, tables, and examples. State the target behavior
rather than a list of prohibitions.

Keep `SKILL.md` lean, since an agent that preloads it pays for every line on
every run. When the domain is too large for one file, `SKILL.md` becomes a router
and the depth moves to reference files loaded on demand:
`skills/<name>/SKILL.md` holds the trigger, the non-obvious rules, and a map of
the references, and each topic lives at `skills/<name>/reference/<topic>.md`.

Pointers to a reference use the form `<skill>/reference/<file>.md`; the validator
checks they resolve.

Keep shell-injection tokens inside inline code in every skill and agent file;
one bare at the start of a line runs whenever the file loads. The validator
checks this too.

## Cross-Cutting Skills

- `coding-guardrails` for any agent that implements code or configuration, or
  reviews a diff for quality. Analysis agents with their own rubric (security,
  frontend audit) and documentation agents go without it.
- `spec` for design-first planning.

Wire them in through the harness's preload mechanism rather than a runtime
instruction, so they are present even for agents whose tool set excludes the
skill tool.

## Sharing

Every skill reaches Claude Code. Sharing with another harness is a symlink,
`platforms/<harness>/skills/<name>` → `../../../skills/<name>`, plus whatever that
harness's index needs (see its reference). A workflow skill whose point is
Claude-only machinery stays unlinked.

## Validation Checklist

`scripts/validate-config.py` enforces most of this; run it after any change.

- [ ] Identifiers match: agent filename = `@name` = `name:`; skill directory =
      `name:`.
- [ ] Every frontmatter key is one the harness reads, and every tool name exists.
- [ ] Cross-references resolve: skill → agent, agent → skill, skill →
      reference file.
- [ ] A workflow skill is explicit-only on every harness it is linked to, and
      Claude Code's index mentions it.
- [ ] Colors follow the harness's rule and are unique across its roster.
- [ ] Read-only agents restrict writes through the harness's mechanism and say so
      in the body.
- [ ] Every skill an agent depends on is preloaded or loadable by that agent.
- [ ] Guidance is stated once: no Guidelines bullet repeats a step or a skill.
- [ ] A new or edited skill passes `skill-design`: the description names its
      triggers, depth is disclosed, and the body is free of the failure modes it
      catalogs.
- [ ] Each platform index lists the new artifact where that harness needs it
      (see the references), and any README stays in sync.
