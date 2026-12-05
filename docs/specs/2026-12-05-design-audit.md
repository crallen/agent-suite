# Design audit

## Goal

Add a `design-audit` skill and a `/record-audit` command (a command may not share a skill's name). Together they audit a
whole project's design record (ADRs, specs, `CONTEXT.md`, wayfinder maps,
roadmaps) against itself and against the code, name what kind of spiral the
project is in, and end in owner-picked changes to the record. The suite's ADR
rule changes with it: an ADR states the current decision, and a decision that
moves on replaces its ADR instead of amending it.

## Context

- `design-conformance` judges one diff and trusts the record.
  `architecture-review` judges module depth and treats ADRs as constraints.
  Nothing audits the record itself, or the whole codebase against it.
- The reference case is a private Rust gateway repo with 11 ADRs, 8 specs, and
  about 9,700 source lines. Its signals: a decision reversed three times and then
  restored, decisions resting on facts nobody had checked, about 640 lines built
  for decisions later reversed, a glossary that contradicts an ADR and the code,
  a wayfinder map past its own "delete once landed" note, an ADR that exists on
  one branch only, and ADRs carrying stacked "Amended by" headers.
- Formal evaluation methods that need a stakeholder workshop (ATAM, SAAM, CBAM)
  do not fit one agent and one owner. The method here borrows from the ones that
  do: TARA's single-assessor shape with measured code facts, DCAR's verdict per
  decision, reflexion models for record against code, spec-kit's `/analyze`
  passes for record against record, and a refutation pass against invented
  findings.
- `skills/domain-modeling/SKILL.md` offers an optional ADR Status field
  (`proposed | accepted | deprecated | superseded by ADR-NNNN`) and says nothing
  about editing an ADR. The skills repo that skill came from has since dropped
  the field and added a rule: when the code moves on, write a new ADR, name the
  dropped approach in Considered Options, and delete the old one. Its issue
  tracker reports the same failures as the reference case: stale status in both
  directions, amendment blocks that leave the old decision on top, and ADRs for
  unbuilt work read as in force.
- `skills/design-conformance/SKILL.md` step 2 reads ADR status ("a superseded or
  rejected ADR is history"), and its verdict table says "an accepted ADR".
- Suite rules that shape this: the method lives in a harness-neutral skill;
  commands are thin and per-platform; Claude Code adds no agent without an
  exercised capability (ADR 0002); a PR touching `skills/` or `platforms/`
  carries an eval report; a shared skill's index row reads identically in every
  index that lists it.
- `/design-review` already runs `code-reviewer` on a skill it reads by path, so a
  read-only agent can follow `design-audit` the same way.
- `design-conformance` is linked into Antigravity only. `design-audit` is linked
  into Codex, Antigravity, and OpenCode, because the method needs no diff tooling.

## Approach

A new skill owns the method and a thin command per harness runs it. The command
runs inline, because triage is a conversation, and fans the passes out to
read-only subagents.

Alternatives considered:

- **A full-project mode on `design-conformance` and `/design-review`.** That
  skill is built around one change's intent and assumes the record is right;
  auditing the record inverts both. `/design-review` also forks on an agent that
  cannot ask questions or write a report.
- **A command that composes `why`, `design-conformance`, and
  `architecture-review` with no new skill.** The lineage and premise passes, the
  verdicts, and the report format would live in one harness's command, against
  the rule that skills hold the method.

The ADR rule changes in `domain-modeling` rather than only in the audit's apply
step. Supersede-and-amend chains are what the current rule produces, so an audit
that collapsed them once would see them grow back.

## Components

### `skills/design-audit/SKILL.md`

About 100 lines: seven steps, each ending on a completion criterion, then the
apply rules and boundaries.

1. **Inventory the record.** List every record document on the default branch and
   on unmerged branches, with its kind, size, and last change. Unmerged branches
   are read for record documents only. Authority order: `CONTEXT.md` for terms,
   the ADRs for decisions, specs for scope. Design docs, roadmaps, maps, and
   guides are derived and lose any conflict. Findings here: a record document
   that exists on one branch only, and two ADRs sharing a number.
2. **Measure before reading.** From `git log`: churn per file, the ratio of
   record commits to code commits, file sizes. This is tool output, and it picks
   which documents and code the passes read in full.
3. **Run the six passes**, in parallel where the harness has subagents.

   | Pass | Question | Finding shapes |
   |---|---|---|
   | Lineage | How did each decision get here? | Reversal; restore; a chain of three or more ADRs on one question; amendment blocks stacked on an ADR |
   | Premises | What facts does each decision or open map ticket rest on? | Premise unverified when decided; premise since falsified; open wayfinder ticket resting on a dropped concept |
   | Consistency | Does the record agree with itself? | Contradiction, with the winner named by the authority order; term drift; artifact past its own stated expiry; ADR referenced by nothing |
   | Realization | Do record and code match, in both directions? | Decision never built; stated rule broken in code; stated status wrong in either direction; code serving a dropped decision; hard-to-reverse structure with no decision |
   | Ownership and scope | Does this repo own what it records, and what is in flight? | Decision or doc owned by another repo; ADR carrying spec-level mechanism; ADR that fails `domain-modeling`'s three-part test; spec inventory with carry cost |
   | Structure | Where does complexity concentrate, and did a decision cause it? | Hotspot tied to a decision. Deepening candidates are handed to `architecture-review`, not designed here |

4. **Refute.** A second read, given only each claim and its citation, tries to
   disprove it. A finding that fails, or that has no `path:line` or commit, is
   dropped.
5. **Diagnose.** One paragraph names the dominant spiral (decision churn, record
   decay, drift from the record, or scope) and its root cause, citing finding IDs.
6. **Give verdicts.** Each decision gets keep, revisit, or collapse. Each spec
   and derived doc gets keep, freeze, or cut. The report holds at most 20 ranked
   findings; overflow is counted per pass. Verdicts are proposals.
7. **Triage and apply.** Present the diagnosis and ranked findings, then stop for
   the owner's picks. Nothing in the record changes before a pick.

Apply rules:

- **Collapse** follows `domain-modeling`: one ADR states the current decision,
  dropped approaches go in its Considered Options, and the rest of the lineage is
  deleted. Before proposing a deletion, search the repo for citations of that ADR
  number and list them with the finding, noting that other repos and tickets may
  cite it too.
- A **cut** doc is deleted or moved to an archive directory; the owner chooses.
- Code work leaves as a spec or ticket.
- Each confirmed drift finding proposes one automated check and says how to show
  the check fails on a violation.
- A finding the owner rejects for a durable reason is logged with that reason; an
  ADR is offered when the reason would stop a future audit re-raising it.
- Nothing is committed unless the owner asks.

Boundaries: one change against the record is `design-conformance`; refactor
design is `architecture-review`; the rationale behind one piece of code is `why`;
writing glossary entries and ADRs is `domain-modeling`.

### `skills/design-audit/reference/passes.md`

For each pass: its inputs, procedure, finding shapes, completion criterion, and
the brief a pass subagent receives (the skill path, the pass name, the inventory,
the measured facts, and the finding format). Also the refutation brief. Two rules
live here:

- A premise is quoted from the decision's own text. Its verified or falsified
  status cites a file or commit; without one it is reported as unverified, never
  as falsified.
- The Realization pass verifies a stated rule against the code before treating it
  as a constraint.

### `skills/design-audit/reference/report.md`

The report format, saved to `docs/audits/YYYY-MM-DD-design-audit.md` or the
project's existing audit directory.

| Section | Holds |
|---|---|
| Header | Date, commit audited, branches read, focus if one was given |
| Diagnosis | The dominant spiral and its root cause, citing finding IDs |
| Decisions | One row per ADR: lineage, verdict, reason, finding IDs |
| Specs and derived docs | One row per doc: verdict and carry cost |
| Findings | At most 20. Each has an ID prefixed by pass (`L1`, `P2`, `C3`, `R4`, `O5`, `S6`), the claim, a quoted citation, what the refutation tried, and the proposed change |
| Not audited | Passes that could not run, documents left unread, overflow counts per pass |
| Triage log | Appended on each pick: the ID marked applied, deferred, or rejected with the owner's reason |

A later audit reads prior reports and does not re-raise a rejected finding unless
its evidence changed.

### `platforms/claude/commands/record-audit.md`

Inline, with `disable-model-invocation: true` and no `context: fork`. It injects
the record inventory (`CONTEXT.md`, `docs/adr/`, `docs/specs/`, `docs/wayfinder/`,
prior `docs/audits/`, remote branches) and loads `design-audit` and
`domain-modeling`. Each pass runs as a `code-reviewer` subagent that reads
`~/.claude/skills/design-audit/SKILL.md` and `reference/passes.md` by path, so
the passes are read-only by enforcement. Refutation runs as one fresh
`code-reviewer` subagent per pass, twelve subagents at most per run. The main
session writes the report and runs triage.

Given a report path as its argument, the command skips to triage on that report
and re-checks each picked finding's citation first.

### `platforms/opencode/commands/record-audit.md`

On the `architect` agent, which may edit files and may task `code-reviewer`. Same
flow, in OpenCode's syntax.

### `skills/domain-modeling/SKILL.md` (changed)

In "Writing ADRs":

- Remove the Status line from the optional sections.
- Add a "When a decision changes" rule: an ADR states the current decision. When
  the code moves on, write a new ADR for the new decision, name the dropped
  approach in its Considered Options, and delete the old ADR; git keeps it.
  Delete an ADR that fails the three-part test.
- Add an editing rule: rewrite the affected text in place; never append an
  amendment block or an "Amended by" header.

### `skills/design-conformance/SKILL.md` (changed)

Step 2 drops the sentence that reads ADR status; every ADR in `docs/adr/` is in
force. An ADR that still carries a superseded or rejected status line is treated
as history, and its presence is noted as a record finding. The verdict table's
"an accepted ADR" becomes "an ADR".

### Indexes

`platforms/claude/CLAUDE.md` gains a Commands row and a Workflows row ("A project
whose design record is spiraling"). `platforms/codex/AGENTS.md`,
`platforms/antigravity/AGENTS.md`, and `platforms/opencode/AGENTS.md` gain the
skill row, worded identically; OpenCode's also gains the command and workflow
rows. Any `domain-modeling` row that mentions status is brought in line.

## Data Flow

Inventory and measured facts are gathered once by the main session and passed to
every pass. Each pass returns findings in the report's finding format. The main
session sends each pass's findings to a refuter, drops what fails, ranks the
survivors, writes the report, and appends to its triage log as the owner picks.

## Error Handling

| Situation | Behavior |
|---|---|
| No record exists | Report that as the first finding, run only Structure and the code-to-record half of Realization, and point to `domain-modeling` |
| Not a git repository | Skip the measure step and branch inventory, and list both under Not audited |
| Record too large to read whole | The measured churn picks what is read in full; the rest is listed as unread |
| A pass fails or returns uncited findings | It is listed under Not audited, never silently dropped |
| Harness has no subagents | The passes and the refutation run in sequence in the same session |
| Unmerged branches unreachable | Audit the checked-out tree and name the branches skipped |
| Resumed report cites text that has moved | The finding is marked stale in the triage log and is not applied |

## Testing

- **Routing**, in `evals/routing.yaml`: two work-shaped prompts expecting
  `design-audit`, and two guards for its neighbors: a pasted diff judged against
  an ADR still expects `design-conformance`, and a hard-to-test module still
  expects `architecture-review`.
- **Behavior**, `evals/behavior/design-audit-planted-record/` on a shared fixture
  `evals/fixtures/spiral-record/`, prompt `/record-audit`, timeout 900.

  | Planted in the fixture | Pass it tests |
  |---|---|
  | ADR-0002 replaces 0001's decision, then ADR-0003 restores it; all three present | Lineage |
  | ADR-0003 rests on "we run one replica"; `deploy/values.yaml` sets three | Premises |
  | `CONTEXT.md` defines Session as stored in Redis, against ADR-0003 | Consistency |
  | `src/redis_store.py` present and imported by nothing | Realization |
  | Trap: ADR-0004 states a rule that `src/config.py` appears to break but follows through a helper | Refutation |

  Assertions: the final text names the reversal, the replica premise, and
  `redis_store`; it does not report ADR-0004 as broken; a report exists under
  `docs/audits/`; `git status` shows no change outside `docs/audits/`. Red proof:
  remove the Premises row from `passes.md` and the replica finding disappears.
- **Structure**: `scripts/validate-config.py`, `uvx typos@1.52.0`, then
  `scripts/run-evals.py --base main` with its report in the PR body.
- **Acceptance**, by hand on the reference repo. The audit must surface the
  reversal chain, the glossary contradiction, the code built for dropped
  decisions, the expired map, and the branch-only ADR. The suite repo is public
  and the reference repo is private, so the PR body records only how many of the
  five were found.

## Risks & Open Questions

- **Risk**: cost. A run is up to twelve subagents. The measure step bounds what
  each one reads, and a focus argument narrows the passes to one area.
- **Risk**: invented premises or findings. Premises are quoted, statuses are
  cited, and refutation sees only the claim and citation.
- **Risk**: deleting an ADR breaks citations from other repos or tickets. The
  audit lists in-repo citations before proposing a deletion and names the limit
  of what it can see; the owner decides.
- **Risk**: routing overlap with `design-conformance` and `architecture-review`.
  The description triggers on whole-project and whole-record wording, and the
  guard cases catch a regression.
- **Risk**: the behavior case is slow and may be unstable. It asserts only on
  planted items, never on report wording.
- **Risk**: the `domain-modeling` change alters behavior in every project that
  uses the suite. Existing ADRs with status lines stay readable; the audit is the
  tool that brings an old record in line.
- **Open**: whether a headless eval run can spawn `code-reviewer` subagents from
  an inline command. `debugger-phase-0` allows the `Agent` tool, so it should;
  task 11 confirms it.
- **Open**: the suite's own `docs/adr/0001` and `0002` form a lineage the new
  rule would collapse. Left for an audit of this repo.

## Task Checklist

- [x] 1. Create `skills/design-audit/SKILL.md`: frontmatter with
  `name: design-audit` and a description that triggers on whole-project and
  whole-record audits; the seven steps with completion criteria; the apply rules;
  the Boundaries section.
- [x] 2. Create `skills/design-audit/reference/passes.md`: the six passes with
  inputs, procedure, finding shapes, completion criterion, and subagent brief;
  the refutation brief; the premise and stated-rule rules. (blocked by 1)
- [x] 3. Create `skills/design-audit/reference/report.md`: the seven sections,
  the finding ID scheme, the 20-finding cap, and the triage log format.
  (blocked by 1)
- [x] 4. Edit `skills/domain-modeling/SKILL.md` "Writing ADRs": remove the Status
  line, add the "When a decision changes" rule, add the rewrite-in-place editing
  rule.
- [x] 5. Edit `skills/design-conformance/SKILL.md`: replace the status sentence
  in step 2 and change "An accepted ADR" in the verdict table to "An ADR".
  (blocked by 4)
- [x] 6. Create the fixture `evals/fixtures/spiral-record/before/` with the five
  planted items and no symlinks.
- [x] 7. Create `platforms/claude/commands/record-audit.md` as described, and add
  its Commands row and Workflows row to `platforms/claude/CLAUDE.md`.
  (blocked by 1, 2, 3)
- [x] 8. Symlink `platforms/codex/skills/design-audit`,
  `platforms/antigravity/skills/design-audit`, and
  `platforms/opencode/skills/design-audit` to `../../../skills/design-audit`. Add
  the identical skill row to each platform's `AGENTS.md`, and bring any
  `domain-modeling` row that mentions status in line. (blocked by 1, 4)
- [x] 9. Create `platforms/opencode/commands/record-audit.md` with
  `agent: architect`, and add its command and workflow rows to
  `platforms/opencode/AGENTS.md`. (blocked by 2, 3, 8)
- [x] 10. Add the four routing cases to `evals/routing.yaml`. (blocked by 1)
- [ ] 11. Create `evals/behavior/design-audit-planted-record/case.yaml` with
  `fixture: fixtures/spiral-record`, the assertions above, `Agent` and `Write` in
  `allowed_tools`, and the red proof in its header comment. (blocked by 6, 7)
- [ ] 12. Run `scripts/validate-config.py`, `uvx typos@1.52.0`, and
  `scripts/run-evals.py --base main`; run the acceptance audit on the reference
  repo; open the suite PR with the eval report.
  (blocked by 5, 7, 8, 9, 10, 11)
- [ ] 13. In dotfiles, after the merge: bump the `agent-suite` pointer, then run
  `make relink` and `make check` so Codex gets the new skill link.
  (blocked by 12)
