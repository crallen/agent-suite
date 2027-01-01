---
name: prototype
description: Throwaway prototype workflow — routes between a single-file HTML demo for logic/state questions and multiple UI variants for visual questions. Load when building a prototype to answer a design question before committing to it, or when the user invokes it by name.
argument-hint: [question or design to prototype]
---

# Prototype

A prototype is **throwaway code that answers a question**. The question decides the shape. Start by reading the repository state with `git status --short`, and state the question being answered before building anything. Once the prototype runs, hand it to the user to drive.

## Pick a Shape

Identify which question is being answered — from the user's prompt, the surrounding code, or by asking if the user is around:

- **"Does this logic / state model feel right?"** → read `prototype/reference/logic.md`.
- **"What should this look like?"** → read `prototype/reference/ui.md`.

The two shapes produce very different artifacts — getting this wrong wastes the whole prototype. If the question is genuinely ambiguous and the user isn't reachable, default to whichever shape better matches the surrounding code (a backend module → logic; a page or component → UI) and state the assumption at the top of the prototype.

Build the logic shape yourself. For the UI shape, use the host's live browser preview when available, or hand it to the harness's frontend agent where it has one so the variants are checked in a browser.

## Rules That Apply to Both Shapes

1. **Throwaway from day one, and clearly marked as such.** Locate the prototype close to where it will actually be used so context is obvious — but name it so a casual reader can see it's a prototype. Don't invent new top-level structure; obey the project's existing conventions.
2. **Trivial to run.** A UI prototype starts from one command in the project's existing task runner — `pnpm <name>`, `python <path>`, `bun <path>`, etc. A logic prototype is one HTML file the user opens by double-click. Either way, the user starts it without thinking.
3. **No persistence by default.** State lives in memory. If the question explicitly involves a database, hit a scratch DB or a local file with a clear "PROTOTYPE — wipe me" name.
4. **Skip the polish.** No tests, no error handling beyond what makes the prototype runnable, no abstractions. The point is to learn something fast, then move it off the working branch.
5. **Surface the state.** After every action (logic) or on every variant switch (UI), render the full relevant state so the user can see what changed.
6. **Keep it off the main line when done.** Commit the prototype to a throwaway `prototype/<name>` branch cut from the working branch, never merged, then switch back; the working branch never carries it. Fold the decision into the real code only once the user has given a verdict. The prototype branch keeps it as a primary source a later reader can re-run.

## When Done

Capture the *answer* — the verdict and the question it settled — somewhere durable (commit message, ADR, issue, or the spec), with a pointer to the prototype's branch. If the user is around, that capture is a quick conversation; if not, leave a `NOTES.md` on the prototype branch so they (or you, on the next pass) can fill in the verdict.
