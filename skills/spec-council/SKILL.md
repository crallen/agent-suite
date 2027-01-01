---
name: spec-council
description: Review a spec before implementation with reviewers from several model providers in rounds until all approve
argument-hint: [spec path, target score N, reviewer models, or focus (optional)]
disable-model-invocation: true
---

# Spec Council

Put a spec in front of three independent reviewers on different model providers, and iterate until they agree the spec is ready to implement. Different model families catch different blind spots; that disagreement is the point. Other skills' files named below sit in the skills directory that holds this one: `council/reference/reviewers.md` is `<skills dir>/council/reference/reviewers.md`.

## 1. Settle the spec

Locate the spec named in the request. When none is named, check the conversation for a freshly drafted spec or list `docs/specs/*.md` newest first (and root `DESIGN.md` if present), pick the most recent, and confirm with the user if ambiguous.

Read the spec in full, plus `CONTEXT.md`, `CONTEXT-MAP.md`, repo steering docs (`AGENTS.md` or `CLAUDE.md`), and the titles in `docs/adr/` when present. Note the spec's starting line count so you can spot scope creep across rounds. If the spec still contains unfilled `TBD` or `TODO` sections, stop and ask whether to fill them first or review as-is.

Done when the spec path is confirmed, read in full, and the design-record paths are known.

## 2. Seat the council

Seat three reviewers as `council/reference/reviewers.md` says: who sits, how to reach each provider (preferring host cross-provider delegation when available, otherwise headless CLIs), and the fallback for an unreachable one. Launch all three seats in parallel with the same brief:

```
Review only. Edit, commit, push, and comment on nothing; start no subagents.
Spec: <absolute path to spec>
Repo: <absolute path>
Context: <one or two sentences on goal, constraints, out-of-scope areas, and any requested focus>
Design record: <paths to CONTEXT.md, docs/adr/, and repo steering docs if present, else "none">

Read the spec in full and verify its claims against the actual codebase and design
record. Check:
1. Codebase reality: referenced files, symbols, callers, invariants, and existing mechanisms.
2. Architecture and system design (when applicable): whether the chosen approach is the right structural bet, module depth and seam placement (flag shallow wrappers or speculative abstractions), coupling and dependency direction, state ownership and source of truth, data flow, contract/schema evolution, and rollout or scaling bottlenecks.
3. Design conformance: ADR precedent, domain ownership, canonical terms, and repo conventions.
4. Soundness: failure modes, concurrency, idempotency, partial failure, data integrity, and security/trust boundaries.
5. Implementability: ambiguity, interface contracts, testability, and task-graph dependencies.

Skip prose nits and out-of-scope wishlists. Report only findings that would cause bugs,
rework, or ambiguity during implementation.

Reply: SCORE: <n>/10, then one line per finding:
F1 [blocker|should|nit] <spec section> <issue and codebase evidence>. Fix: <smallest spec change>
```

## 3. Run rounds

Let the whole round finish before editing the spec. Check every finding against the codebase, design record, and spec yourself — a reviewer's severity is a claim, not a verdict:

- **Real blocker or should (local to the chosen approach):** make the smallest edit to the spec that resolves it — fix wrong paths or symbols, tighten interfaces or seams, add missing failure/rollout handling or task edges, or cut shallow wrappers and speculative complexity.
- **Architecture, scope, or product decision:** when a real blocker challenges the chosen architecture or approach, requires a product tradeoff, or materially changes the spec's goal or size, stop and ask the user before editing or starting another round.
- **Wrong:** record the contradicting evidence (`file:line`, symbol, or ADR) for the next round.
- **Nit or out-of-scope wishlist:** decline in one line.

Re-seat only the seats still short of done: a score below target N (9 when none was given), or an open `blocker` or `should`. A seat already at target with none open sits out the round and carries its last score.

Send each re-seated reviewer a follow-up in parallel (continuing its existing child thread or starting fresh with the original brief plus the delta, as `council/reference/reviewers.md` describes). Include:

- A concise summary of what changed in the spec, with instruction to re-read the spec file on disk.
- Every prior finding from that seat, marked fixed (how), disputed (with codebase or ADR evidence), or declined (one-line reason).
- Instruction to mark each prior finding `resolved` or `still open`, review only the changed sections and any gaps they expose, and reply with a fresh `SCORE: <n>/10` and findings in the original format.

Stop when any of these holds:

- **Approved:** every seat scores at least N with no open `blocker` or `should`.
- **Split:** a finding you disputed with evidence that its reviewer still marks `still open` is a split, not a reason for another round; stop once no other open blockers or shoulds remain.
- **Round cap:** three rounds finished without agreement (a round limit is not approval).

## 4. Report

Deliver a single self-contained report in the conversation:

1. **Score table:** one row per seat, one column per round, naming the provider, resolved model, any fallback, and each child thread's verbatim link when one exists. Write `no score` where a reviewer gave none, and `carried` where a seat sat out a round.
2. **Spec size:** starting and final line counts.
3. **Revisions made:** grouped by spec section, noting which seats raised each finding.
4. **Declined or disputed findings:** one line each with the reason and evidence.
5. **Splits or open blockers** (when not approved): each side in two or three lines, with your recommendation for the user to decide.
6. **Verdict:** whether the spec is ready to implement or blocked on user decisions.
