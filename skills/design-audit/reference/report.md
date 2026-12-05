# Design Audit Report

The report is the audit's one durable output. Save it to
`docs/audits/YYYY-MM-DD-design-audit.md`, or to the project's existing audit
directory under the same name. Triage on a resumed audit appends to the same file;
a new audit writes a new one.

## Sections

The report holds seven sections, in this order.

| Section | Holds |
|---|---|
| Header | Date, commit audited (full SHA), branches read, focus if one was given |
| Diagnosis | One paragraph: the dominant spiral (decision churn, record decay, drift from the record, or scope) and its root cause, every claim citing a finding ID |
| Decisions | One row per ADR in the inventory: lineage, verdict (keep, revisit, collapse), reason, finding IDs |
| Specs and derived docs | One row per spec, design doc, roadmap, wayfinder map, or guide: verdict (keep, freeze, cut) and carry cost |
| Findings | At most 20, ranked, in the finding format below |
| Not audited | Passes that could not run, documents left unread, branches skipped, overflow counts per pass |
| Triage log | One entry per owner pick, appended as triage runs |

Lineage is the chain of ADRs and commits that brought a decision to its current
text, oldest first. Carry cost is what keeping a doc costs: the code it keeps
alive, the readers it misleads, or the upkeep it demands. Every row in both
tables carries a verdict; a row with no finding gives its reason in a few words.

## Finding format

Every pass returns findings in this format, and the report prints them in it.

| Field | Holds |
|---|---|
| ID | Pass prefix plus rank, assigned when the report is written |
| Claim | One sentence stating what is wrong, in the finding shape the pass names |
| Citation | The decisive text quoted verbatim, with its `path:line` or commit SHA |
| Refutation | What the refutation read tried in order to disprove the claim, and why the claim held |
| Proposed change | The change to the record, or the spec or ticket the code work leaves as |

The prefix names the pass: `L` Lineage, `P` Premises, `C` Consistency,
`R` Realization, `O` Ownership and scope, `S` Structure. The number is the
finding's rank across the whole report, so the top finding is 1 whatever its
pass: `L1`, `P2`, `C3`, `R4`, `O5`, `S6`. A pass numbers its findings provisionally
in its own sequence, with Refutation empty, so the refuter can answer by ID; the
refute step fills Refutation, and ranking replaces each provisional number with
the rank. Ranking comes before the Diagnosis and the table rows are written,
so every ID they cite is final. Once a report is saved its IDs never change, because the triage log and later
audits cite them.

A finding with no `path:line` or commit to quote is dropped before ranking. Some
findings carry more in Proposed change, from the skill's apply rules:

- **Collapse** lists every citation of the ADR number found in the repo, and notes
  that other repos and tickets may cite it too.
- **Confirmed drift** proposes one automated check and says how to show it fails
  on a violation.

Rank by consequence: a finding that explains why decisions or documents keep
going wrong outranks one that describes a single symptom. Keep the top 20 and
count the rest under Not audited, per pass, by prefix.

## Triage log

Append one entry per pick, never editing an earlier entry. Each entry names the
date, the finding ID, and one status:

| Status | Entry carries |
|---|---|
| applied | What changed in the record, or the spec or ticket the code work became |
| deferred | Why, and where the finding is tracked until then |
| rejected | The owner's reason in the owner's words, and whether an ADR was written for it |
| stale | The cited text has moved since the report was written; the finding is left unapplied |

Before applying a pick on a resumed report, re-read its citation. Mark the finding
stale when the quoted text no longer sits at the cited location.

## Prior reports

Read every prior report in the audit directory before ranking. Re-raise a finding
an earlier triage log rejected only when its evidence has changed: the cited text
differs, or a new citation supports the claim. A re-raised finding names the prior
report's date and ID and says what changed. A finding that reappears after being
applied is evidence the fix did not hold, and its Proposed change says so.

## Skeleton

```markdown
# Design Audit: YYYY-MM-DD

- **Commit audited:** <full SHA> on <default branch>
- **Branches read:** <branch names, or "default only">
- **Focus:** <focus, or "whole record">

## Diagnosis

<One paragraph: the dominant spiral and its root cause, citing finding IDs.>

## Decisions

| ADR | Lineage | Verdict | Reason | Findings |
|---|---|---|---|---|
| 0003 <title> | 0001, 0002, 0003 | collapse | <reason> | L1, R4 |

## Specs and derived docs

| Doc | Kind | Verdict | Carry cost | Findings |
|---|---|---|---|---|
| docs/specs/<name>.md | spec | freeze | <cost> | O5 |

## Findings

### L1: <claim>

- **Citation:** `docs/adr/0003-<name>.md:12`: "<quoted text>"
- **Refutation:** <what was tried and why the claim held>
- **Proposed change:** <change, spec, or ticket>

## Not audited

- **Passes:** <pass and why, or "none">
- **Unread:** <documents left unread>
- **Branches skipped:** <branch names>
- **Overflow:** L 2, R 3

## Triage log

- YYYY-MM-DD L1 applied: <what changed>
- YYYY-MM-DD R4 rejected: "<owner's reason>"; ADR 0012 written
```
