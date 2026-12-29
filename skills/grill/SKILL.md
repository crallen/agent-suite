---
name: grill
description: Structured interrogation workflow for stress-testing a plan — one frontier question at a time with a recommendation, codebase-grounded answers, and a shared-understanding gate before any action. Load when the user wants to grill a plan or design, or invokes it by name; pairs with domain-modeling for terminology and ADR writes.
argument-hint: [plan or topic to grill]
---

# Grill

Grill the plan or topic the user names: interrogation and design dialogue only, no implementation. Start by reading the repository state with `git status --short` and `git log --oneline -10`.

Load `domain-modeling` alongside this skill: grilling reshapes the domain model as terms and decisions crystallize, and that skill owns the terminology lenses, CONTEXT.md upkeep, and ADR discipline.

## Interrogation Workflow

Map the plan as a **design tree**: every decision branches into the decisions that hang off it. The **frontier** is every decision whose prerequisites are already settled — the questions you can ask *now* without guessing at answers you haven't heard yet.

Ask **one frontier question per message**, always. Batching lets the user skim past the hard ones. Pick the frontier question that constrains the most of what's left — the one whose answer reshapes the largest part of the tree — and put that one to the user. Then wait.

Present each question in two parts: the reasoning as prose, then the decision as a lettered list of options.

**Lead with prose.** A short bold title carrying the question's number (`**Q3 — <title>**`), the challenge and any context, then your recommended answer on its own line, clearly marked. Rich reasoning lives here, where markdown renders it properly. Do not use decorative emoji.

**Then list the options inline**, in the same message, as a markdown list with **one option per line** — never run together in a sentence. Letter them `A`, `B`, `C`, each a concise label, the recommended option first and tagged "(Recommended)". Leave a blank line before the list so it renders as one:

```markdown
Which do you want?

- **A.** Keep sessions in Postgres (Recommended)
- **B.** Move sessions to Redis
- **C.** Store sessions in signed cookies
```

The options capture the decision; the argument stays in the prose above, never crammed into an option label. Do not use the harness's structured question tool — it detaches the options from the reasoning, so the user is asked to decide without the argument in view. Stop there and wait; the user answers by letter or in their own words.

Never pose a neutral question — you're stress-testing, not surveying, so a recommendation is mandatory. Number questions consecutively across the whole session, so an earlier decision can be referred to by its number.

Each answer reshapes the tree: a settled decision pushes the frontier outward and unblocks the questions that depended on it. Anchor the agreed answer as a resolved decision, recompute the frontier, then ask the next question. Do not move on while the current question is unsettled — if an answer reveals a contradiction or gap, stay on that branch until it's resolved.

Finding **facts** is your job, never the user's. When a frontier question needs a fact from the environment, read the relevant files — or dispatch a fresh-context subagent for anything sizable — instead of asking. Don't block on it: a running exploration is an unsettled prerequisite, so ask a frontier question that doesn't depend on it while the report comes back. **Decisions** belong to the user: put each one to them and wait.

The session is done when the frontier is empty: every branch of the design tree visited, every fact looked up, nothing left silently assumed. Implementation starts only after the user confirms shared understanding.
