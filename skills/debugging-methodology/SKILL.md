---
name: debugging-methodology
description: The debugging discipline — build a pass/fail feedback loop before anything else, rank falsifiable hypotheses and show them, tag instrumentation for removal, fix at a correct test seam or record that none exists. Load before diagnosing a bug, a failing or flaky test, or unexplained behavior, even when the cause looks obvious from the code, and when advising someone on how to track one down.
---

# Debugging Methodology

A phased workflow for investigating bugs end-to-end. The most important phase is Phase 0 — building a reliable feedback loop. Everything else is mechanical once you have one.

If `CONTEXT.md` exists at the repo root, read it before exploring — the domain glossary helps you orient to the relevant modules. Also check `docs/adr/` in the area you're touching for recorded decisions.

## Redact

This skill has you show commands, output, and captured artifacts. Replace every secret with `<REDACTED>` before showing it, and build loops against environment variables so the credential stays in the environment. Captured artifacts carry auth headers: quote only the lines that carry the signal. If the redacted output is not enough to diagnose from, say so and ask.

## Phase 0: Build a Feedback Loop

**This is the skill.** If you have a fast, deterministic, agent-runnable pass/fail signal for the bug, you will find the cause. If you don't, no amount of staring at code will save you. Spend disproportionate effort here.

### Strategies — try in roughly this order

1. **Failing test** at whatever seam reaches the bug — unit, integration, e2e.
2. **Curl / HTTP script** against a running dev server.
3. **CLI invocation** with a fixture input, diffing stdout against a known-good snapshot.
4. **Headless browser script** (Playwright / Puppeteer) — drives the UI, asserts on DOM/console/network.
5. **Replay a captured trace.** Save a real network request / payload / event log to disk; replay it through the code path in isolation.
6. **Throwaway harness.** Spin up a minimal subset of the system that exercises the bug code path with a single function call.
7. **Property / fuzz loop.** If the bug is "sometimes wrong output", run 1000 random inputs and look for the failure mode.
8. **Bisection harness.** If the bug appeared between two known states (commit, dataset, version), automate "boot at state X, check, repeat" so you can `git bisect run` it.
9. **Differential loop.** Run the same input through old-version vs new-version (or two configs) and diff outputs.
10. **Structured manual loop.** Last resort. If a human must click, produce a structured script so the loop is at least repeatable and captured output feeds back to you.

### Iterate on the loop itself

Once you have *a* loop, ask: Can I make it faster? Can I make the signal sharper (assert on the specific symptom, not "didn't crash")? Can I make it more deterministic (pin time, seed RNG, freeze network)? A 2-second deterministic loop is a debugging superpower. A 30-second flaky loop is barely better than nothing.

### Non-deterministic bugs

The goal is not a clean repro but a **higher reproduction rate**. Loop the trigger 100×, parallelize, add stress, narrow timing windows. A 50%-flake bug is debuggable; 1% is not — keep raising the rate.

### When you genuinely cannot build a loop

Stop and say so explicitly. List what you tried. Ask for: (a) access to the environment that reproduces it, (b) a captured artifact (log dump, HAR file, core dump), or (c) permission to add temporary production instrumentation. Do **not** proceed to hypothesize without a loop.

### Completion criterion

Phase 0 is done when you can name **one command** you have already run at least once, with its invocation and output shown, that is:

- [ ] **Red-capable**: it drives the bug's code path and asserts the user's exact symptom, so it goes red on this bug and green once fixed. "Runs without erroring" does not qualify.
- [ ] **Deterministic**: the same verdict every run, or a pinned high reproduction rate for a flaky bug.
- [ ] **Fast**: seconds, not minutes.
- [ ] **Agent-runnable**: you can run it unattended.

Reading code to build a theory before this command exists is the failure this skill prevents. No red-capable command, no Phase 1.

## Phase 1: Reproduce and Minimize

Run the loop. Watch the bug appear.

Confirm:
- [ ] The loop produces the failure mode the **user** described — not a different failure that happens to be nearby. Wrong bug = wrong fix.
- [ ] The failure is reproducible across multiple runs (or at a high enough rate to debug against for non-deterministic bugs).
- [ ] You have captured the exact symptom (error message, wrong output, slow timing) so later phases can verify the fix actually addresses it.

Then shrink the repro to the smallest scenario that still goes red. Cut inputs, callers, config, data, and steps **one at a time**, re-running the loop after each cut. A minimal repro leaves fewer parts to suspect in Phase 3 and becomes the regression test in Phase 5. Done when every remaining element is load-bearing: removing any one turns the loop green.

## Phase 2: Gather Evidence

Collect before theorizing: the exact error output, recent changes on every branch, runtime state at the decision points (inputs, branch taken, config values, stored state), and the health and versions of external dependencies.

## Phase 3: Form Hypotheses

Generate **3–5 ranked hypotheses** before testing any of them. Single-hypothesis generation anchors on the first plausible idea.

Each hypothesis must be **falsifiable**: state the prediction it makes.

> Format: "If `<X>` is the cause, then `<changing Y>` will make the bug disappear / `<changing Z>` will make it worse."

If you cannot state the prediction, the hypothesis is a vibe — discard or sharpen it.

**Show the ranked list to the user.** They often have domain knowledge that re-ranks instantly ("we just deployed a change to #3"), or know hypotheses they've already ruled out. Don't block on it: proceed with your ranking, and put the list, with which hypothesis held, in your final report so the user sees it even when interim messages are hidden.

## Phase 4: Test Hypotheses

Test each hypothesis systematically, starting with the most likely. **Change one variable at a time.**

**Tool preference:**
1. **Debugger / REPL inspection** if the env supports it. One breakpoint beats ten logs.
2. **Targeted logs** at the boundaries that distinguish hypotheses.
3. Never "log everything and grep".

**Tag every debug log** with a unique prefix, e.g. `[DEBUG-a4f2]`. Cleanup at the end becomes a single grep. Untagged logs survive; tagged logs die.

**Performance regressions:** logs are usually wrong. Instead: establish a baseline measurement (timing harness, `performance.now()`, profiler, query plan), then bisect. Measure first, fix second.

**Elimination techniques:**
- **Binary search (bisect)**: Narrow the problem space by half at each step.
- **Substitution**: Replace a suspected component with a known-good version. If the bug disappears, you've found the culprit.
- **Isolation**: Remove components until the bug disappears (or add components until it appears).

## Phase 5: Fix and Verify

Write the regression test **before the fix** — but only if there is a **correct seam** for it. A correct seam is one where the test exercises the *real bug pattern* as it occurs at the call site. A shallow seam (unit test that can't replicate the chain that triggered the bug) gives false confidence.

**If no correct seam exists, that itself is the finding.** Note it — the codebase architecture is preventing the bug from being locked down. This is a candidate for `architecture` work.

With a seam: minimized repro becomes a failing test there, and you watch it fail; when you forced the failure by mutating code or a fixture, diff against a clean copy to prove the mutation landed. Then the minimal root-cause fix, test passes, then re-run the Phase 0 loop against the original un-minimized scenario and search the codebase for variants of the same pattern.

## Phase 6: Cleanup and Post-Mortem

Required before declaring done:

- [ ] Original repro no longer reproduces (re-run the Phase 0 loop)
- [ ] Regression test passes (or absence of seam is documented)
- [ ] All `[DEBUG-...]` instrumentation removed (`grep` the prefix)
- [ ] Throwaway prototypes or harnesses deleted
- [ ] The hypothesis that turned out correct is stated in the commit / PR message — so the next debugger learns

**Then ask: what would have prevented this bug?** If the answer involves architectural change (no good test seam, tangled callers, hidden coupling), hand off to `architecture` with the specifics. If it is a missing check, pointer, or standard in the agent's environment, that is a `retro` finding. Make the recommendation *after* the fix is in — you have more information now than when you started.

