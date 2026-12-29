---
name: skill-design
description: Design principles for writing and reviewing skills well — predictability, information hierarchy, leading words, progressive disclosure, and the failure modes that make a skill unpredictable. Load when authoring, refactoring, or critiquing a skill's content or other text an agent reads every session, such as `CLAUDE.md` or `AGENTS.md` (distinct from skill-builder, which covers file layout and frontmatter schemas).
---

# Skill Design

A skill exists to wrangle determinism out of a stochastic system. **Predictability** — the agent taking the same *process* every run, not producing the same output — is the root virtue; every lever below serves it. A brainstorming skill should predictably diverge: its tokens vary, its behavior doesn't.

## Invocation

This suite has two skill kinds, and they map onto one design axis — whether the **agent** can reach the skill or only the **human** can:

- A **method skill** is knowledge the agent reaches for mid-task. Its **description** lets the agent fire it autonomously, lets other skills reach it, and lets an agent preload it via `skills:`. It pays a permanent **context load** — the description sits in the window every turn, and a preloaded body is injected whole at startup. This is the model-invoked kind.
- A **workflow skill** is an action the human decides to take. It runs when the human names it, and preloading one makes no sense — it is a task prompt, not knowledge. It spends **cognitive load**: what the human must hold in their head, which skills exist and when to reach for each. That cost is the price of human agency, not something to minimize: spend it where human judgment matters, remove it where it does not. This is the user-invoked kind.

Both kinds live under `skills/` and are shared, so a workflow skill's body stays as harness-neutral as a method skill's; anything only one harness reads goes in frontmatter. Where a harness offers a key that strips the description from the agent's reach, workflow skills set it: they cost zero **context load**, and human-only invocation becomes something the harness enforces rather than an index asking the model nicely. Where a harness has no such key, the description is still loaded, so keep it short.

Choose by what the skill *is*: knowledge the agent should consult mid-task is a method skill, an action the human initiates is a workflow skill. A method skill may also take an argument when invoked by name; that does not make it a workflow skill. The cost follows from that choice — a method skill's description is permanently loaded, so prune it hard; a workflow skill's is read by the human alone.

When workflow skills multiply past what the human can hold in their head, that piled-up cognitive load is cured by a **router**: an index table that names them and when to reach for each. (`frontend-patterns` plays an analogous routing role, though for reference files rather than skills.)

## Writing the description

A method skill's **description** does two jobs — state what the skill is, and list the **branches** that should trigger it. Every word adds **context load**, so a description earns harder pruning than the body:

- **Front-load the leading word.** The description is where a **leading word** does its invocation work.
- **One trigger per branch.** Synonyms renaming a single branch are **duplication** — collapse them; keep only genuinely distinct branches.
- **Cut identity already in the body.** Keep the description to triggers plus any "when another skill needs…" reach clause.

## Information hierarchy

Skill content is **steps** and **reference**, mixed freely — a skill can be all steps, all reference, or both. The **information hierarchy** ranks each piece by how immediately the agent needs it:

1. **In-skill step** — an ordered action in `SKILL.md`, the primary tier. Each step ends on a **completion criterion**: the condition telling the agent the work is done. Its *clarity* (can the agent tell done from not-done?) resists premature completion; its *demand* ("every modified model accounted for", not "produce a change list") sets the **legwork**, the reading and digging the agent does within the step rather than offloading to the user. Demand is not step-bound: a body of flat reference can carry an exhaustiveness bar too ("every rule applied").
2. **In-skill reference** — a definition, rule, or fact consulted on demand. Often a legitimately flat peer-set (every rule of a review on one rung) — a fine arrangement, not a smell.
3. **Disclosed reference** — reference pushed into a separate file (`reference/*.md`), reached by a **context pointer** and loaded only when the pointer fires. An **external reference** sits one step further out: a plain file with no description, not invocable, that any skill can point at. It is the natural shared home for material two workflow skills both need, since neither should fire the other.

Push too little down and the top bloats (**sprawl**); push too much and you hide material the agent needs. That tension is the whole decision.

**Progressive disclosure** is the move down the ladder — out of `SKILL.md` into a linked file — so the top stays legible. In this suite it is the reference-file pattern: a router `SKILL.md` plus `reference/*.md` loaded on demand. **Branching** is the cleanest disclosure test: inline what every branch needs, push behind a pointer what only some branches reach. A **context pointer**'s *wording*, not its target, decides when and how reliably the agent reaches the material — a must-have target behind a weak pointer is a variance bug, so sharpen the wording before inlining.

Where the ladder decides *how far down* a piece sits, **co-location** decides *what sits beside it*: keep a concept's definition, rules, and caveats under one heading rather than scattered, so reading one part brings its neighbors. The test is that the skill reads like documentation written for the agent. Scattering is distinct from duplication: duplication repeats one meaning in two places, scattering fragments one meaning across many.

Preloaded skills are injected whole, so keep a preloadable reference skill lean and disclose its depth into `reference/*.md` the agent Reads on demand.

## When to split

**Granularity** is how finely you divide skills; each cut spends one of the two loads, so split only when the cut earns it:

- **By invocation** — split off a reference skill when a distinct **leading word** should trigger it on its own, or an agent must preload it. You pay **context load** for the always-loaded description, so that independent reach must be worth it.
- **By sequence** — split a run of **steps** when the steps still ahead (a step's **post-completion steps**) tempt the agent to rush the one in front (**premature completion**). Hiding them across a real context boundary — a workflow hand-off or a `context: fork` subagent, since an inline reference-skill call clears nothing — encourages more **legwork** on the current step.

## Leading words

A **leading word** is a compact concept already living in the model's pretraining that the agent thinks with while running the skill (e.g. *lesson*, *fog of war*, *tracer bullets*). Repeated as a token — never restated as a sentence — it accumulates a distributed definition and anchors a whole region of behavior in the fewest tokens, by recruiting priors the model already holds.

It serves predictability twice. In the body it anchors *execution*: the agent reaches for the same behavior every time the word appears. In the description it anchors *invocation*: when the same word lives in your prompts, docs, and code, the agent links that shared language to the skill and fires it more reliably — so word a description with the leading words you already reach for.

Hunt for restatements a leading word retires: a triad spelled out at three sites, a description spending a sentence to gesture at one idea. "fast, deterministic, low-overhead" collapses to a *tight* loop; "a loop you believe in" becomes the loop going *red* on the bug — a fuzzy gate turned into a binary observable. Reach for an existing pretrained word first; a coined word recruits no priors and you pay its definition in tokens.

## Pruning

Keep each meaning in a **single source of truth** — one authoritative place, so changing the behavior is a one-place edit.

The **environment** is a source of truth too: build scripts, config files, the directory layout, `--help` output. A skill that restates it is a **cache** — a copy of a lookup, earning its load only when the lookup is expensive. Cache what the agent cannot find by looking: the unwritten convention, the reason behind a choice, the gotcha no config confesses. Leave the one-file, one-command lookups to the environment, where they cannot go stale.

Check every line for **relevance**: does it still bear on what the skill does? Then hunt **no-ops** sentence by sentence — run the no-op test on each in isolation, and when one fails, delete the whole sentence rather than trim its words. Be aggressive: most prose that fails should go, not be rewritten.

## Failure modes

Use these to diagnose a skill under review — each names a symptom and the lever that cures it:

- **Premature completion** — ending a step before it's genuinely done, attention slipping to *being done*. A between-steps failure: a skill with no steps that quits early is thin legwork under an unmet demand, not this. Two forces pull: the visible post-completion steps forward, the completion criterion's clarity back. Sharpen the criterion first (cheap, local); only if it is irreducibly fuzzy *and* you observe the rush, hide the later steps by splitting across a real context boundary.
- **Duplication** — the same meaning in more than one place. Costs maintenance and tokens, and inflates a meaning's rank on the ladder past its real weight.
- **Sediment** — stale layers that settle because adding feels safe and removing feels risky. The default fate of any skill without a pruning discipline.
- **Sprawl** — a skill simply too long, even when every line is live and unique. The cure is the ladder: disclose reference behind pointers, and split by branch or sequence so each path carries only what it needs.
- **No-op** — a line the model already obeys by default, so you pay load to say nothing. The test: does it change behavior versus the default? A weak leading word (*be thorough* when the agent already is) is a no-op, and a louder word is no cure: current models over-apply emphasis. Delete the line, or, where the default genuinely falls short, name the concrete behavior or completion criterion you want.
- **Negation** — steering by prohibition backfires: *don't think of an elephant* names the elephant and makes it more available. Prompt the **positive** — state the target behavior so the banned one is never spoken; keep a prohibition only as a hard guardrail you can't phrase positively, and even then pair it with what to do instead.
