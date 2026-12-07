---
name: record-audit
description: Audit a whole project's design record (ADRs, specs, CONTEXT.md, wayfinder maps, roadmaps) against itself and against the code, name the spiral it is in, and end in owner-picked changes to the record. Load when asked to audit or clean up a project's ADRs, specs, or design docs as a whole, when decisions keep being reversed and the record no longer matches the code, or when the user invokes it by name.
argument-hint: [focus area or pass names, or a prior report path to resume triage (optional)]
---

# Record Audit

An audit of the **design record** as a whole: does it agree with itself, does it
agree with the code, and which kind of spiral is it in? The output is a ranked
report and owner-picked changes to the record, never code changes. Load
`domain-modeling` alongside this skill. Work the steps in order; each ends on its
completion criterion.

## Mode

Pick the mode from what the user gave. A path to an existing audit report under
`docs/audits/` means **resume**: skip to step 7 on that report, and re-read each
picked finding's citation before applying it. Anything else is a **focus**, an
area of the project or pass names, that narrows the passes and goes in the report
header. Nothing given audits the whole record.

Being asked for the audit is the request to save the report, so write it without
asking first.

## Steps

### 1. Inventory the record

Start from `git log -1 --format='%H (%D)'`, `git branch -a --no-merged HEAD`, the
glossary (`CONTEXT.md` or `CONTEXT-MAP.md`), and the Markdown files under
`docs/adr`, `docs/specs`, and `docs/wayfinder`. List every record document on the
default branch and on unmerged branches, with its kind, size, and last change. Read unmerged branches for record documents only.

Authority order: `CONTEXT.md` for terms, the ADRs for decisions, specs for scope.
Design docs, roadmaps, wayfinder maps, and guides are derived and lose any conflict.

Record here a document that exists on one branch only, and two ADRs sharing a number.

Done when every record document on every reachable branch is listed with its kind,
or the record is confirmed absent.

### 2. Measure before reading

From `git log`, take churn per file, the ratio of record commits to code commits,
and file sizes. These are tool output, not judgment, and they pick which documents
and code the passes read in full.

Done when each pass has a measured list of what it reads in full.

### 3. Run the six passes

Run them in parallel where the harness has subagents, in sequence otherwise. Run
each pass as a read-only reviewer subagent where the harness has one, so no pass
can edit; it reads this skill by path, as the pass brief says. Each
pass gets the inventory and the measured facts, and returns findings in the
report's finding format. `record-audit/reference/passes.md` holds each pass's
procedure, its brief, and the rules for premises and stated rules; read it before
starting a pass.

| Pass | Question | Finding shapes |
|---|---|---|
| Lineage | How did each decision get here? | Reversal; restore; a chain of three or more ADRs on one question; amendment blocks stacked on an ADR |
| Premises | What facts does each decision or open map ticket rest on? | Premise unverified when decided; premise since falsified; open wayfinder ticket resting on a dropped concept |
| Consistency | Does the record agree with itself? | Contradiction, with the winner named by the authority order; term drift; artifact past its own stated expiry; ADR referenced by nothing |
| Realization | Do record and code match, in both directions? | Decision never built; stated rule broken in code; stated status wrong in either direction; code serving a dropped decision; hard-to-reverse structure with no decision |
| Ownership and scope | Does this repo own what it records, and what is in flight? | Decision or doc owned by another repo; ADR carrying spec-level mechanism; ADR that fails `domain-modeling`'s three-part test; spec inventory with carry cost |
| Structure | Where does complexity concentrate, and did a decision cause it? | Hotspot tied to a decision; deepening candidates go to `architecture-review` |

Done when every pass has returned findings or is listed under Not audited.

### 4. Refute

A second read, given only each claim and its citation, tries to disprove it: a
fresh read-only reviewer subagent per pass, given the refutation brief, so a run
spawns twelve subagents at most. Write the report and run triage yourself. Drop
a finding that fails, and one with no `path:line` or commit to cite.

Done when every surviving finding records what the refutation tried.

### 5. Rank and diagnose

Rank the surviving findings by consequence, keep at most 20, and count the
overflow per pass; ranking assigns the final IDs. Then write one paragraph naming
the dominant spiral (decision churn, record decay, drift from the record, or
scope) and its root cause, citing those IDs.

Done when the findings carry final IDs, and the paragraph names one spiral with
every claim citing a finding.

### 6. Give verdicts

Each decision gets keep, revisit, or collapse. Each spec and derived doc gets keep,
freeze, or cut. Verdicts are proposals. Write the report in the format of
`record-audit/reference/report.md`.

Done when every ADR, spec, and derived doc in the inventory has a verdict and the
report is saved.

### 7. Triage and apply

Present the diagnosis and the ranked findings, then stop for the owner's picks.
The record stays unchanged until the owner picks. Append each pick to the report's
triage log.

Done when every picked finding is applied, deferred, or rejected in the triage log.

## Apply Rules

- **Collapse** follows `domain-modeling`: one ADR states the current decision,
  dropped approaches go in its Considered Options, and the rest of the lineage is
  deleted. Before proposing a deletion, search the repo for citations of that ADR
  number and list them with the finding, noting that other repos and tickets may
  cite it too.
- A **cut** doc is deleted or moved to an archive directory; the owner chooses.
- Code work leaves the audit as a spec or a ticket.
- Each confirmed drift finding proposes one automated check and says how to show
  the check fails on a violation.
- A finding the owner rejects for a durable reason is logged with that reason. Offer
  an ADR when the reason would stop a future audit re-raising it.
- Commit only when the owner asks.

## When the Audit Cannot Run Whole

| Situation | Behavior |
|---|---|
| No record exists | Report that as the first finding, run only Structure and the code-to-record half of Realization, and point to `domain-modeling` |
| Not a git repository | Skip the measure step and the branch inventory; list both under Not audited |
| Record too large to read whole | Measured churn picks what is read in full; list the rest as unread |
| A pass fails | List it under Not audited |
| A pass returns uncited findings | Drop them and count them under Not audited; keep the cited ones |
| The harness has no subagents | Run the passes, then each refutation, in sequence in the same session |
| Unmerged branches unreachable | Audit the checked-out tree and name the branches skipped |
| A resumed report cites text that has moved | Mark the finding stale in the triage log and leave it unapplied |

## Boundaries

One change judged against the record is `design-conformance`. Refactor design is
`architecture-review`; the Structure pass hands deepening candidates to it. The
rationale behind one piece of code is `why`. Writing glossary entries and ADRs is
`domain-modeling`.
