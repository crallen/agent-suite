# Logic Prototype

A single self-contained HTML file — a **shareable demo** — that lets anyone drive a state model by clicking buttons. Use this when the question is about **business logic, state transitions, or data shape**: the kind of thing that looks reasonable on paper but only feels wrong once you push it through real cases.

One file with nothing to install can go to a non-developer — a designer, a product owner, a domain expert — so it speaks their language, not the code's.

## When This Is the Right Shape

- "I'm not sure if this state machine handles the edge case where X then Y."
- "Does this data model actually let me represent the case where..."
- "I want to feel out what the API should look like before writing it."
- Anything where someone wants to **press buttons and watch state change**.

## Process

### 1. Isolate the Logic in a Portable Module

Put the logic that answers the question in one `<script>` block written as a small, pure module that could be lifted into the real codebase later, or serve as the reference implementation when the real code is in another language. The page around it is throwaway; the module isn't.

Right shapes to consider:
- **A pure reducer** — `(state, action) => state`. Good when actions are discrete events and state is a single value.
- **A state machine** — explicit states and transitions. Good when "which actions are even legal right now" is part of the question.
- **A small set of pure functions** over a plain data type. Good when there's no implicit current state — just transformations.
- **A class or module with a clear method surface** when the logic genuinely owns ongoing internal state.

Pick the shape the question calls for, not the one easiest to wire to a page. Keep it pure: no DOM, no `document`, no button handlers reaching inside it. The page calls into the module; nothing flows the other direction.

### 2. Build the Page

Plain HTML, CSS, and JavaScript, everything inline: no framework, no bundler, no server, so it opens by double-click and survives being emailed. Label every button and field in **domain language** (`CONTEXT.md` where present), never the reducer's identifiers.

Top to bottom:

1. **Title and the question** the demo explores, in a visible intro.
2. **Current state** as a readable panel of labeled fields, not a raw JSON dump, re-rendered after every click with what just changed called out.
3. **Free-play buttons**, one per action, always available, so anyone can poke the model in any order.
4. **Guided scenarios**, one per tab: a plain-language description of the situation and what to watch for, then the ordered buttons to press. Starting a scenario resets to a known initial state so it runs the same way every time. Cover the happy path, a tricky edge case, and an attempt at something that should be illegal.

Keep it restrained: clean typography, generous spacing, one accent color, no animation.

### 3. Hand It Over

Save the HTML file, and when the host supports inline HTML rendering, render the prototype directly in the conversation as well so the user can drive it immediately; otherwise give the user the file path or open it for them. The interesting moments are "wait, that shouldn't be possible" or "huh, I assumed X would be different" — those are the bugs in the *idea*. If they want new actions or a new scenario, add them.

### 4. Capture the Answer

When the prototype has done its job, ask what it taught them, then capture it as the skill's *When Done* describes. The validated reducer, machine, or function set lifts into the real module; the HTML file goes to the prototype branch, where it stays re-runnable by double-click.
