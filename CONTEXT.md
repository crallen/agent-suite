# Agent suite

Agents and skills shared across Claude Code, Codex, and Antigravity, and the
evals that show they shape behavior.

## Language

### Artifacts

**Preload**:
A skill injected whole into an agent's context at start through its `skills:`
frontmatter. Not a capability on its own: it is how an agent whose tool list lacks
the Skill tool gets its method and report format.
_Avoid_: bundled skill

**Implementer brief**:
The prompt `implement-spec` gives each implementer subagent: spec path, task
number, and the skills to load. The path most implementation-skill loads arrive by.
_Avoid_: task prompt

**Workflow skill**:
A skill the user invokes by name to run a task, explicit-only on every harness that
can enforce it. Named after the slash command it replaced.
_Avoid_: command

**Method skill**:
A skill the model loads when its description matches the work, carrying a method,
house rules, or a report format.
_Avoid_: knowledge skill

**Chain**:
A sequence of workflow skills run from one request, each either named by the user
as a step or declared by a workflow skill the user invoked, with "run the `<name>`
workflow".
_Avoid_: pipeline

### Installation

**Version**:
One commit's runtime content, exported from Git, verified and sealed read-only in
the installer's version store.
_Avoid_: release, snapshot, install

**Pin**:
The exact commit, named by its full SHA in a lock file, that selects the **stable**
**version**. Never a branch, tag or local path.
_Avoid_: lock (the file that holds the pin), revision pointer

**Stable**:
The mode of a harness whose **activation** follows the one **version** every stable
harness shares. The default for a newly installed harness.
_Avoid_: release mode, production

**Activation**:
The source one installed harness's links resolve through: the **stable** **version**
or a **development override**'s checkout.
_Avoid_: deployment, current

**Development override**:
An **activation** that points one harness at a developer's working checkout,
leaving the other harnesses and the **pin** unchanged.
_Avoid_: dev install, local link

### Evals

**Style case**:
A behavior case asserting that one house-style rule shows in the output.

**Freedom case**:
A behavior case asserting the suite leaves the model's judgment intact: no ceremony
on trivial work, clear tasks finished, a question only when a request is genuinely
ambiguous.
_Avoid_: negative case

**Red proof**:
A run with a case's guarded rule removed, or a constraining rule added, showing the
case's assertions can fail. It proves the case can catch something, not that the
rule is needed.
_Avoid_: ablation

**Ablation**:
Five runs of a style case with every copy of one rule removed from everything the
run loads, testing whether the model follows the rule unprompted. Only five green
runs out of five make the rule a cut candidate.
_Avoid_: red proof

### Rule classes

**Rule list**:
The per-skill table that classifies every rule, cites its evidence, and records the
owner-approved decision before a cut.
_Avoid_: ledger

**House style**:
A rule stating the owner's preference that the model would not follow unprompted.

**Counter-correction**:
A rule that corrects a known model tendency, such as over-abstracting or widening a
diff.

**Textbook**:
A rule the model follows without being told, shown by ablation or judged so in the
rule list.
_Avoid_: common knowledge

**Restatement**:
A rule already stated in another file the same run loads: a skill, an agent body,
an index document, or the implementer brief.
_Avoid_: duplicate
