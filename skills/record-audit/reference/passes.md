# Record Audit Passes

The procedure for each of the six passes in `record-audit/SKILL.md` step 3, the
brief a pass subagent receives, and the refutation brief for step 4. Each pass is
its own section; a pass reads only its own section, the shared brief, and the
files the brief names.

Every finding a pass returns uses the finding format in
`record-audit/reference/report.md`. A finding without a `path:line` or commit to
cite is not a finding; leave it out rather than return it uncited.

## The Pass Brief

The main session sends each pass subagent the same brief with the pass's fields
filled in. Point at material that already lives in the repo; paste only what the
main session produced in steps 1 and 2. Replace `<skills dir>`, in this brief and
the refutation brief, with the absolute path of the directory this skill is
installed in, up to but not including `record-audit/`.

```text
Read <skills dir>/record-audit/SKILL.md, then the "<Pass>" section of
<skills dir>/record-audit/reference/passes.md, and run that pass. Change no
file, and do not read or write any persistent memory in this run.

Repository: <path>, commit <sha>. Focus: <area, or "whole project">.

Inventory (step 1): <every record document: path, branch, kind, size, last change>

Measured facts (step 2): <churn per file, record-to-code commit ratio, file sizes>
Read in full: <the measured list for this pass>
<the pass's "Brief adds" line, filled in>

Return each finding with:
- a provisional ID prefixed by pass: <letter>1, <letter>2, ... (ranking renumbers it)
- the finding shape, named as in the pass's table
- the claim, in one sentence
- the citation: path:line or commit, with the cited text quoted
- the proposed change to the record or the code
Use the finding format in <skills dir>/record-audit/reference/report.md, not
any review format of your own. Then list what
you could not read and why. If there are no findings, say so and list what
you read.
```

| Pass | ID letter |
|---|---|
| Lineage | `L` |
| Premises | `P` |
| Consistency | `C` |
| Realization | `R` |
| Ownership and scope | `O` |
| Structure | `S` |

What the refutation tried is filled in after step 4; a pass leaves it empty.

## Lineage

**Inputs**: every ADR on every branch in the inventory, the history of each ADR
file, and the specs and docs that cite an ADR number.

**Procedure**:

1. Group the ADRs by the question each one decides. Match on the question, not the
   title: two ADRs choosing where session state lives are one group whatever they
   are named.
2. Order each group by date and number, and read the history of each file in it.
   A decision rewritten inside one file is part of the lineage too.
3. Mark each change of direction. A later ADR that replaces an earlier decision is
   a **reversal**; one that returns to an option an earlier ADR dropped is a
   **restore**.
4. Scan every ADR for amendment blocks, "Amended by" headers, and status lines
   naming another ADR.

| Finding shape | Cite |
|---|---|
| Reversal | both ADRs' decision lines, or the commit that rewrote the decision |
| Restore | the dropping and the restoring decision lines |
| Chain of three or more ADRs on one question | each ADR in the chain |
| Amendment blocks stacked on an ADR | each block's header line |

**Brief adds**: the ADR numbers and paths on each branch.

**Done when** every ADR sits in a group, possibly of one, with its order and each
change of direction stated.

## Premises

**Inputs**: every ADR, every open wayfinder ticket, `CONTEXT.md`, and the
configuration, deployment, and code files a premise names.

A **premise** is a factual claim a decision rests on: a count, a load, a
dependency's behavior, a deployment shape, who uses the system. A preference or a
goal is not a premise.

**Rule**: a premise is quoted from the decision's own text, never inferred or
paraphrased. Its status is **verified** or **falsified** only with a citation of
the file or commit that shows it; without one it is **unverified**, never
falsified.

**Procedure**:

1. For each ADR and open ticket, quote each premise from its text, with
   `path:line`. A decision that states none records "no factual premise stated".
2. Search the repo for evidence on each premise: configuration, deployment
   manifests, code, commit messages. Cite what settles it today.
3. For a premise not verified today, read the repo as it stood at the commit that
   added the decision. If nothing then showed it either, it was **unverified when
   decided**.
4. For each open wayfinder ticket, list the concepts it rests on and check each
   against the current ADRs and `CONTEXT.md`. A concept a later decision dropped
   makes the ticket rest on a dropped concept.

| Finding shape | Cite |
|---|---|
| Premise unverified when decided | the quoted premise, and the decision's commit |
| Premise since falsified | the quoted premise, and the file or commit showing the contrary fact |
| Open wayfinder ticket resting on a dropped concept | the ticket line, and the decision that dropped the concept |

**Brief adds**: the configuration and deployment files in the inventory, and the
commit that added each ADR.

**Done when** every ADR and open ticket has its premises quoted with a status each,
or records "no factual premise stated".

## Consistency

**Inputs**: `CONTEXT.md`, every ADR, every spec, and every derived doc.

**Procedure**:

1. For each term `CONTEXT.md` defines, search the record for it and its synonyms,
   and compare each use with the definition.
2. For each pair of documents that state the same thing differently, name the
   winner by the authority order in `record-audit/SKILL.md` step 1: `CONTEXT.md`
   for terms, ADRs for decisions, specs for scope, derived docs last.
3. Search each document for a stated expiry: "delete once", "until", "temporary",
   a date, a milestone. Check whether the condition has been met, and cite the
   commit or file that meets it.
4. Search the repo for each ADR's number and title. An ADR no document or code
   comment cites is referenced by nothing.

| Finding shape | Cite |
|---|---|
| Contradiction, winner named | both statements, and which wins |
| Term drift | each differing use; one concept under two names, or one name for two concepts |
| Artifact past its own stated expiry | the expiry line, and what met its condition |
| ADR referenced by nothing | the ADR's title line, and the search run |

**Brief adds**: the term list from `CONTEXT.md`.

**Done when** every defined term and every ADR number has been searched across
the record.

## Realization

**Inputs**: every ADR and spec, `CONTEXT.md`, the code in the pass's read-in-full
list, and who imports or calls each module in it.

**Rule**: a stated rule is a claim about the code until the code confirms it.
Before treating it as a constraint, trace each place the rule applies through
helpers, wrappers, configuration loaders, and other indirection to where the
behavior happens. Report a rule as broken only with a citation of the path that
breaks it end to end. A rule the code follows through a helper is realized.

**Procedure**, record to code:

1. For each decision, find the code that realizes it: built, partly built, or
   never built, with a citation.
2. For each stated rule, apply the rule above.
3. For each stated status ("accepted", "implemented", "planned", a ticked spec
   task), compare it with the code. Wrong in either direction is a finding.

**Procedure**, code to record:

4. For each module in the read-in-full list, name the decision it serves. Search
   for its importers and callers; a module that serves a dropped decision, or that
   nothing reaches, is a finding.
5. List hard-to-reverse structure: persisted schema, wire and file formats, public
   interfaces, major dependencies. Each needs a decision behind it.

| Finding shape | Cite |
|---|---|
| Decision never built | the decision line, and the search that found no code |
| Stated rule broken in code | the rule line, and the end-to-end path that breaks it |
| Stated status wrong in either direction | the status line, and the code or its absence |
| Code serving a dropped decision | the module, its importers or their absence, and the decision that dropped it |
| Hard-to-reverse structure with no decision | the structure's definition |

**Brief adds**: the module list with sizes, and the record's stated rules.

**Done when** every decision has a realization status with a citation, and every
module in the read-in-full list is tied to a decision or reported.

## Ownership and scope

**Inputs**: every ADR and spec, `CONTEXT.md` or `CONTEXT-MAP.md`, the README and
agent instructions, any cross-repo map the workspace names, and the code tree.

**Procedure**:

1. For each decision and doc, find the code it governs. Code that lives in another
   repo, or a map naming another repo as owner, makes it owned elsewhere.
2. Read each ADR for spec-level mechanism: file paths, step lists, function
   signatures, task breakdowns. The decision stays; the mechanism belongs in a spec.
3. Apply the three-part test in `domain-modeling` "Writing ADRs" to each ADR: hard
   to reverse, surprising without context, a real trade-off.
4. For each spec, record whether its work is done, in flight, or abandoned, from
   its task checklist and the commits since. Its **carry cost** is the reading a
   newcomer pays for it plus the code it left behind for work never finished.

| Finding shape | Cite |
|---|---|
| Decision or doc owned by another repo | the doc, and the owner's code or map entry |
| ADR carrying spec-level mechanism | the mechanism lines |
| ADR that fails the three-part test | the ADR, and the part it fails |
| Spec inventory with carry cost | each spec, its state, and its carry cost |

**Brief adds**: the cross-repo map path, if the workspace names one.

**Done when** every ADR has an ownership and test result, and every spec has a
state and a carry cost.

## Structure

**Inputs**: the measured churn and sizes, the history of the hottest files, and
every ADR.

**Procedure**:

1. Rank files by churn times size and take the top of the list the measure step
   chose.
2. For each hotspot, read the commits behind its churn. Tie it to a decision when
   the commits cite one, follow one, or implement or undo one.
3. Report only hotspots tied to a decision. Name any deepening candidate and hand
   it to `architecture-review`; design no refactor here.

| Finding shape | Cite |
|---|---|
| Hotspot tied to a decision | the file, its churn, and the commits that tie it to the ADR |

**Brief adds**: the ranked hotspot list.

**Done when** every hotspot in the measured list is tied to a decision or marked
untied.

## The Refutation Brief

One refuter per pass, fresh, sees only the claims and citations, never the pass's
reasoning. Strip every other field before sending.

```text
Read the "Refutation" section of <skills dir>/record-audit/reference/passes.md.
Change no file, and do not read or write any persistent memory in this run.

Repository: <path>, commit <sha>.

For each finding below, try to prove the claim false. Return for each:
- the ID
- the verdict: stands, refuted, citation broken, or unverified (a premise only)
- what you tried, in one or two sentences, with the path:line or commit you read

<ID>: <claim>
Citation: <path:line or commit>, "<quoted text>"
```

## Refutation

For each claim:

1. Open the citation. If the quoted text is not there, the verdict is **citation
   broken**.
2. Try the readings that would make the claim false:
   - a helper, wrapper, or configuration path that makes the code follow a rule
     the claim says it breaks;
   - a later commit, another branch, or another document that settles it;
   - an importer, caller, or dynamic load the claim missed;
   - a reading of the quoted text that does not say what the claim says.
3. A premise reported as falsified whose citation does not show the contrary fact
   gets the verdict **unverified**, not refuted. The verdict applies to premises
   only.

The main session drops a finding that is refuted or whose citation is broken, and
records what the refuter tried on each finding that stands. A premise judged
unverified is kept, its claim rewritten in the "Premise unverified when decided"
shape so the report never calls it falsified. An unverified verdict on any other
finding counts as refuted.

**Done when** every finding has a verdict and a note of what was tried.
