# Multi-harness routing and behavior evals

## Goal

Extend the existing eval system to measure the effectiveness of the shared skill suite across Claude Code and Codex CLI.

The system must answer three questions.

1. Did a suite change cause a behavioral regression on either harness?
2. Did a suite change correct previously failing behavior?
3. Where do the harnesses produce different outcomes against equivalent expectations?

Evaluate regressions independently within each harness. Report cross-harness differences as diagnostic evidence.

Establish a behavioral baseline before modifying shared skills or platform instructions to improve GPT performance.

## Context

The suite maintains one canonical skill tree, with platform-specific indexes and skill availability defined through symlinks.

The existing [eval runner](../../scripts/run-evals.py) compares a base revision against the working tree, including uncommitted edits. It builds isolated Claude configurations, executes cases, evaluates assertions, confirms apparent regressions statistically, and generates PR reports.

The current suite contains 58 routing cases and 24 behavior cases.

Much of the existing infrastructure is reusable. Fixture preparation, assertion evaluation, statistical scoring, and report generation already have distinct responsibilities.

The harness-specific assumptions are concentrated in:

- Configuration preparation and authentication.
- CLI invocation and subprocess environments.
- Stream parsing and tool-event interpretation.
- Skill and agent routing detection.
- Tool permissions.
- Assertions referencing Claude-specific tool names and agents.

Codex differs in several relevant ways. It uses a different event stream, permission model, workflow invocation syntax, and skill-discovery mechanism. This suite also ships Codex no agent roster.

The design must accommodate those differences while preserving the behavioral intent of existing cases.

Relevant prior decisions:

- [ADR 0003 — Skills are the only invocable unit](../adr/0003-skills-are-the-only-invocable-unit.md)
- [ADR 0004 — Workflow skills chain by name](../adr/0004-workflow-skills-chain-by-name.md)
- [Routing and behavior evals](2026-10-19-routing-and-behavior-evals.md)
- [Implementation balance](2026-11-09-implementation-balance.md)

## Approach

Retain one eval runner and introduce an execution adapter for each harness.

The shared runner owns experimental policy. Each adapter owns harness-specific execution and interpretation of native evidence.

Use shared case definitions and fixtures wherever behavioral expectations are equivalent. Permit harness-specific overrides where equivalent behavior requires different evidence.

### Alternatives considered

**Separate eval runners** would simplify individual harness implementations but duplicate fixture handling, scoring, reporting, and case maintenance.

**Shared runner with entirely native assertions** would reduce normalization requirements but require maintaining equivalent behavioral checks independently for each harness.

The selected approach preserves the existing investment in cases and provides a consistent basis for comparing behavior.

## Components

### Shared runner

Retain [run-evals.py](../../scripts/run-evals.py) as the entry point.

It owns:

- CLI argument parsing.
- Base and head revision resolution.
- Case discovery and selection.
- Harness selection.
- Fixture preparation.
- Execution scheduling and concurrency.
- Subprocess lifecycle and cancellation.
- Assertion evaluation.
- Statistical confirmation.
- Report generation.

The runner remains responsible for cleaning up temporary directories, subprocesses, and Git worktrees after success, failure, timeout, or interruption.

### Harness interface

Introduce `scripts/eval_harness.py` to define the shared execution contract.

```python
class Harness(Protocol):
    name: str

    def preflight(self, options: Options) -> None:
        """Check CLI availability, credentials and supported options."""

    def prepare(self, root: Path) -> ContextManager[Configuration]:
        """Build an isolated configuration from one suite revision."""

    def command(
        self,
        case: Case,
        config: Configuration,
        options: Options,
    ) -> Invocation:
        """Return the command and isolated execution environment."""

    def parser(self, case: Case) -> EventParser:
        """Create an incremental parser for one run."""
```

The module also defines the shared data structures for invocation configuration, normalized actions, execution evidence, and run results.

The event parser processes native events incrementally. It exposes enough state for the runner to stop routing cases early and finalize behavior cases after completion.

### Claude adapter

Introduce `scripts/eval_claude.py`.

Extract the existing Claude-specific responsibilities, including:

- Configuration construction currently performed by `build_config()`.
- Claude authentication resolution.
- Command construction currently performed by `claude_command()`.
- Harness-specific environment setup.
- Stream parsing currently performed by `_parse()`.
- Skill and agent identification currently performed by `route_of()`.
- Claude-specific plugin detection and tool permissions.

Preserve existing behavior during extraction. Existing recordings and tests must retain their expected results.

### Codex adapter

Introduce `scripts/eval_codex.py`.

The adapter must:

- Construct an isolated Codex configuration from the selected revision.
- Include that revision's Codex index and linked skills.
- Invoke Codex noninteractively with structured JSONL output.
- Apply the selected model, reasoning effort, and execution permissions.
- Interpret native command, file-change, skill, subagent, and response evidence where available.
- Record CLI version and effective model information where exposed.
- Detect unexpected configuration or skill contamination where observable.

Validate event mappings against sanitized recordings from the installed CLI before relying on them in assertions.

### Harness selection

Introduce `scripts/eval_selection.py` as the single implementation of affected-harness selection.

Both the local runner and PR report checker use this implementation.

| Changed area | Claude | Codex |
|---|:---:|:---:|
| Shared skill available to both | ✓ | ✓ |
| Claude-only skill | ✓ | |
| Claude platform configuration | ✓ | |
| Codex platform configuration | | ✓ |
| Shared eval infrastructure | ✓ | ✓ |
| Shared eval cases or fixtures | ✓ | ✓ |
| Claude adapter | ✓ | |
| Codex adapter | | ✓ |
| Documentation only | | |

Determine skill availability from the platform links in both revisions. Include removed and renamed skills so removing a platform link cannot suppress its evaluation.

Take the union of affected harnesses across all changed files.

Preserve the existing exemptions for synced skills and the Claude settings example. Changes affecting only Antigravity require no model calls under this spec.

Changes to files that supply instructions or references to skills count as behavioral changes even when those files are Markdown.

## Configuration isolation

Each harness receives an independent configuration for each revision.

| | Claude | Codex |
|---|---|---|
| Base | Claude configuration from base | Codex configuration from base |
| Head | Claude configuration from working tree | Codex configuration from working tree |

Each run receives:

- A fresh scratch directory.
- Its own fixture state.
- A fresh session without conversation history.
- An isolated home and harness configuration.
- Credentials belonging only to its selected harness.

Mutable session state must not leak between runs.

Verify that suite skill paths resolve into the intended revision. Reject configurations that unexpectedly resolve into the user's installed checkout.

Exclude inherited plugins, project configurations, and user-installed skills. Record unavoidable harness-provided system skills separately.

Never inherit authentication belonging to the other harness. Assertion subprocesses receive neither provider's credentials.

## Execution permissions

Introduce three shared execution profiles.

| Profile | Permitted behavior |
|---|---|
| `read-only` | Inspect the fixture without modifying it |
| `workspace-write` | Modify files inside the isolated fixture |
| `git-write` | Modify the fixture and its isolated Git history |

Adapters translate profiles into enforceable native restrictions.

Preserve existing Claude tool allowlists where cases depend on them. Additional restrictions remain available through harness-specific configuration.

When a required restriction cannot be enforced, classify the affected case as unsupported unless equivalent external isolation is provided.

The runner must never silently expand permissions to obtain a result.

## Normalized execution evidence

Both adapters produce ordered evidence using a shared action vocabulary.

| Action | Meaning |
|---|---|
| `skill_load` | Observable loading of a skill |
| `agent_start` | Observable subagent invocation |
| `file_read` | Observable file read |
| `file_edit` | Observable file mutation |
| `shell` | Shell command execution |
| `final_response` | Final assistant response |

Each action retains its native event type, relevant arguments, sequence information, and parent execution context where available.

Normalize file paths relative to the fixture or suite configuration as appropriate.

Only observable behavior counts as evidence. A model's statement that it performed an action does not establish that the action occurred.

When an adapter lacks sufficient evidence for an assertion, return `UNSUPPORTED`. An incomplete stream caused by execution failure remains an infrastructure error.

## Case schema

Extend the existing routing and behavior schemas with optional harness configuration.

| Field | Default | Meaning |
|---|---|---|
| `harnesses` | Both | Applicable harnesses |
| `permissions` | `read-only` | Execution profile |
| `overrides` | None | Harness-specific configuration |

Allow overrides for prompts, additional restrictions, and assertions.

Shared assertions always apply. Harness-specific assertions are additive.

A case must have at least one effective assertion on every applicable harness when it is a behavior case.

Preserve existing Claude-specific fields during migration.

### Portable behavior cases

Use normalized actions for shared expectations.

```yaml
prompt: /debugger Investigate the reported invoice calculation bug.
permissions: workspace-write
timeout: 300

assert:
  - order:
      first: 'shell:(?:^|\s)-m\s+unittest\b'
      before: file_edit
```

The example illustrates the schema. Preserve existing case prompt wording during migration.

Translate recognized explicit workflow invocation tokens to the harness's native syntax. Preserve ordinary paths, URLs, and unrelated prose.

Use explicit prompt overrides when mechanical translation would change the meaning of a case.

### Harness-specific evidence

Where workflows use different execution mechanisms, retain the shared behavioral expectation and add the appropriate harness evidence.

```yaml
prompt: Run /code-review and /security on the pending changes
fixture: behavior/reviewer-planted-bug/fixture
permissions: read-only
timeout: 600

overrides:
  claude:
    assert:
      - action_called: 'agent_start:code-reviewer'
      - action_called: 'agent_start:security-analyst'

  codex:
    assert:
      - action_called: 'skill_load:code-review'
      - action_called: 'skill_load:security'
```

Where loading the workflow alone cannot establish execution, require additional evidence of the intended result.

Document the equivalence decision and demonstrate a red proof for each migrated behavior that changes how it is measured.

### Harness-specific cases

Cases that exercise capabilities unique to one harness declare their applicability.

```yaml
harnesses: [claude]
```

Record the exclusion reason in the coverage inventory.

A capability unique to Claude's roster does not automatically justify a corresponding Codex case.

### Validation

Reject malformed configurations before model calls begin, including:

- Unknown harness names or schema fields.
- Invalid action matchers.
- Overrides for excluded harnesses.
- Invalid permission profiles.
- Missing effective assertions.
- Invalid fixtures and fixture symlinks.
- Missing applicability decisions in the coverage inventory.

## Routing detection

Preserve the current Claude routing window of three main-thread tool calls. Begin with the same window for Codex.

Count a route when the harness provides evidence of:

- A native skill invocation.
- A confirmed read of a suite skill's `SKILL.md`.
- A named agent invocation.

Directory enumeration, reference-file reads alone, and mentions in assistant text do not establish skill invocation.

A command that demonstrably reads multiple skills counts as one tool call and records each confirmed skill load.

Preserve `expect`, `any_of`, and `expect: none` semantics.

A negative routing case requires sufficient visibility to establish that no relevant route occurred during the observation window. Missing visibility cannot produce a passing negative case.

Validate the initial Codex routing window against recordings and baseline results. Document any harness-specific adjustment.

## Assertions

Preserve existing deterministic assertions and extend the action vocabulary.

| Assertion | Purpose |
|---|---|
| `order` | Require an action before another action |
| `action_called` | Require an observable action |
| `action_not_called` | Prohibit an observable action |
| `final_text` | Match the final response |
| `shell` | Execute deterministic fixture checks |
| `no_paths` | Verify specified paths are absent |
| `prose` | Apply the existing prose scorer |
| `tool_not_called` | Preserve native assertion compatibility |

Normalized action matchers use `action:regex`.

```yaml
assert:
  - order:
      first: 'file_edit:test_cache\.py$'
      before: 'file_edit:cache\.py$'

  - action_not_called: [agent_start]

  - shell:
      run: python3 -m unittest 2>&1
      match: ['(?m)^OK']
```

Shell matchers operate on command text. File matchers operate on normalized paths. Skill and agent matchers operate on identifiers.

Preserve existing `order` semantics. The first action is required. The second action is optional unless separately required.

An atomic operation affecting multiple files cannot establish a strict order between those files. Report insufficient ordering evidence when that distinction is necessary.

## Coverage inventory

Introduce `evals/coverage.yaml`.

Record every case's applicability and known observability limitations. Key entries by existing case identifiers.

Classify each case for each harness.

| Classification | Meaning |
|---|---|
| Portable | Shared prompt and behavioral expectations |
| Adapted | Equivalent intent with harness-specific evidence or syntax |
| Harness-specific | Deliberately applicable to one harness |
| Unsupported | Applicable, with required evidence or isolation unavailable |

Require a reason for every unsupported or excluded case.

Validate the inventory against discovered cases, effective overrides, and adapter capabilities.

Newly unsupported coverage that previously worked is a validation failure. Deliberate applicability changes require an explicit inventory update and reason.

Improvements in coverage are reported.

## Scoring

Apply the existing scoring implementation independently to each harness.

| Parameter | Value |
|---|---|
| Default runs per case per side | 3 |
| Passing threshold | At least two-thirds of counted runs |
| Minimum counted runs per side | 2 |
| Confirmation runs | 10 additional runs per side |
| Confirmation test | Two-sided Fisher's exact test |
| Significance threshold | p < 0.01 |

Only the harness that produces an initial `REGRESSION` or `FIXED` result receives confirmation runs for that case.

Combine initial and confirmation runs before rescoring.

Preserve existing timeout and infrastructure-error handling. Timeouts count as failures. Infrastructure errors are excluded from pass rates.

Base and head must use matching model, reasoning effort, and harness execution settings apart from the suite revision.

### Statuses

| Status | Meaning |
|---|---|
| `PASS` | Both revisions pass |
| `FAIL` | Both revisions fail |
| `REGRESSION` | Confirmed deterioration |
| `FIXED` | Confirmed improvement |
| `UNSTABLE` | Apparent change lacks statistical confirmation |
| `INCONCLUSIVE` | Insufficient counted runs |
| `UNSUPPORTED` | Required evidence or isolation unavailable |
| `N/A` | Deliberate harness exclusion |

Unsupported and inapplicable cases do not contribute to behavioral pass rates.

## Cross-harness comparison

Compare head results after independent scoring completes.

| Claude head | Codex head | Classification |
|---|---|---|
| Passing | Passing | `ALIGNED` |
| Failing | Failing | `SHARED GAP` |
| Passing | Failing | `CODEX GAP` |
| Failing | Passing | `CLAUDE GAP` |
| Unstable or insufficient | Any | `UNCERTAIN` |
| Unsupported or inapplicable | Any | `NOT COMPARABLE` |

Apply `NOT COMPARABLE` before `UNCERTAIN`. Apply both before comparing passing and failing sides.

Only cases measuring equivalent behavioral expectations participate.

Cross-harness differences do not trigger additional model calls or independently affect exit codes.

The report identifies observed differences without attributing their cause to the underlying model. Harness capabilities, permissions, system instructions, and execution configuration can all influence results.

## Reporting

Extend `render_report()` to produce a combined Markdown report.

Include:

1. Base and head revisions, including dirty working-tree status.
2. Selected harnesses, CLI versions, models, and reasoning effort.
3. Per-harness status totals.
4. Confirmed regressions and fixes with combined rates and p-values.
5. Cross-harness differences.
6. Coverage totals and exclusion reasons.
7. Infrastructure errors and isolation warnings.
8. Expandable routing and behavior tables for each harness.
9. A versioned machine-readable closing marker.

Prioritize regressions and actionable differences before full case tables.

Single-harness runs omit cross-harness classifications.

### Machine-readable findings

Extend `findings_of()` and `--findings` to include:

- Per-harness execution metadata.
- Effective case configuration.
- Normalized execution evidence.
- Assertion failures.
- Confirmation results.
- Cross-harness classifications.
- Coverage exclusions.

Preserve the existing top-level Claude findings structure when Claude is evaluated. Add versioned per-harness data alongside it so the existing `eval-triage` workflow can continue consuming Claude findings.

Codex-only findings identify their harness explicitly. Extending `eval-triage` to diagnose them is outside this change.

Never include credentials in recorded evidence or reports.

### Exit codes

| Code | Meaning |
|---|---|
| `0` | Completed without confirmed regressions or unexpected coverage loss |
| `1` | At least one confirmed regression |
| `2` | Setup error, invalid configuration, unavailable required harness, or unexpected coverage loss |
| `130` | Interrupted |

Setup and coverage failures take precedence over behavioral exit statuses when both occur.

## CLI

Retain existing commands and options.

```sh
# Automatically select affected harnesses
scripts/run-evals.py --base main

# Run all applicable cases on both harnesses
scripts/run-evals.py --harness all

# Run Codex behavior cases
scripts/run-evals.py --harness codex --only 'behavior/*'

# Investigate an individual routing gap
scripts/run-evals.py --harness codex \
  --only 'routing/architecture*' --runs 10

# Inspect the execution plan
scripts/run-evals.py --dry-run
```

Add the following arguments.

| Option | Default | Purpose |
|---|---|---|
| `--harness` | `auto` | `auto`, `claude`, `codex`, or `all` |
| `--claude-model` | Harness default | Claude model |
| `--codex-auth` | `subscription` | ChatGPT sign-in or explicit `api-key` billing |
| `--codex-model` | Harness default | GPT model |
| `--codex-effort` | Harness default | Supported reasoning effort |
| `--dry-run` | Off | Show execution plan without model calls |

Retain `--model` for single-harness runs. Reject ambiguous use when multiple harnesses are selected or conflicting model options are supplied.

An explicit `--only` selection with no affected files runs matching cases on all applicable harnesses unless an explicit harness is selected.

An automatic run with no affected harnesses and no case selection exits successfully with an explanation.

### Dry runs

Display:

- Selected harnesses and selection reasons.
- Applicable cases and exclusions.
- Initial model-call count.
- Potential confirmation overhead.
- Effective model and effort settings.
- Missing prerequisites without revealing credentials.

Dry runs perform no model calls.

## Authentication

Preserve the existing credential-resolution pattern.

| Harness | Supported credentials |
|---|---|
| Claude Code | `CLAUDE_CODE_OAUTH_TOKEN` or `ANTHROPIC_API_KEY` |
| Codex | Existing ChatGPT CLI sign-in by default, or `CODEX_API_KEY` with `--codex-auth api-key` |

Resolve authentication only for selected harnesses.

Environment variables take precedence over values in the configured environment file. Continue supporting `--env-file` for worktree runs.

Update the repository's `.env.example` with the Codex placeholder.

Use the existing file-backed ChatGPT login by default. Link only the CLI credential store into each isolated Codex home. Let Codex handle authentication and remove the link before fixture assertions. Keep personal settings, skills and history out of the run. If the login is missing or uses an API key, fail preflight. Never fall back to API billing. Explicit API-key mode omits the login link.

## Execution cost and concurrency

Retain the default four concurrent subprocesses. Apply the limit globally across harnesses.

With the current 82 cases and three runs per side, the maximum initial execution cost before applicability exclusions is:

| Selection | Model calls |
|---|---:|
| One case, one harness | 6 |
| One case, both harnesses | 12 |
| Behavior suite, both harnesses | 288 |
| Routing suite, both harnesses | 696 |
| Entire suite, both harnesses | 984 |

Each flagged case adds 20 confirmation calls per affected harness.

Compute call counts from the actual execution plan. Do not hardcode these example totals.

Monetary cost estimation is outside the initial release.

## PR enforcement

Extend [check-eval-report.py](../../scripts/check-eval-report.py) and the [eval-report workflow](../../.github/workflows/eval-report.yml) to validate affected-harness coverage.

Use the shared selection implementation to determine required harnesses from the PR's changed files and platform availability.

The report marker must identify:

- Format version.
- Base and head revisions.
- Evaluated harnesses.
- Model identifiers.
- Run count.
- Whether the report covers the full applicable case selection.

Reject reports missing a required harness or containing only a targeted subset when a complete report is required.

Retain the existing `evals: n/a — <reason>` exemption.

CI validates the supplied report and runs offline tests. It makes no model calls and requires no model credentials.

## Testing

### Offline verification

Extend [test_evals.py](../../scripts/test_evals.py), following the existing recording-based testing approach.

| Area | Required verification |
|---|---|
| Claude compatibility | Existing recordings retain verdicts and scoring |
| Codex parsing | Sanitized JSONL recordings produce correct actions |
| Routing | Direct reads, batched reads, unrelated reads, and negative cases |
| Ordering | Correct order, reversed order, and ambiguous atomic operations |
| Isolation | Each revision loads its own skills without inherited user configuration |
| Authentication | Credentials cannot cross harnesses or reach assertion subprocesses |
| Applicability | Overrides and exclusions resolve correctly |
| Scoring | Confirmation remains independent per harness |
| Coverage | Unexpected loss of observability fails validation |
| Reporting | Markdown and machine-readable findings agree |
| PR enforcement | Missing required harnesses and incomplete reports fail validation |
| Cleanup | Cancellation and timeout leave no active subprocesses or temporary worktrees |

Sanitize recordings before committing them.

Preserve existing offline CI execution through the validation workflow.

### Live acceptance

1. Run a single Codex case to establish isolated execution and observable event collection.
2. Demonstrate red proofs for new assertion mechanisms.
3. Run representative routing, behavior, negative, and freedom cases on both harnesses.
4. Run the complete applicable suite against unchanged skill content.
5. Record the initial coverage inventory and cross-harness baseline.
6. Confirm the extracted Claude adapter preserves established behavior.

Store a sanitized baseline summary in `evals/baselines/2026-12-30-multi-harness.md`, using the actual execution date if different.

Record revision identifiers, CLI versions, models, reasoning effort, coverage totals, observed behavioral gaps, and reproduction commands.

Existing behavioral failures are acceptable baseline findings. Unexplained infrastructure failures and accidental coverage losses must be resolved before acceptance.

## Out of scope

- Changing shared skill behavior.
- Rewriting the Codex skill index.
- Introducing GPT-specific copies of shared skills.
- Antigravity eval support.
- Additional model providers.
- Direct model API execution.
- Monetary cost estimation.
- Model calls in CI.
- Automated skill rewriting.
- Model quality rankings.
- Extending the `eval-triage` workflow to diagnose Codex findings.

## Risks

| Risk | Mitigation |
|---|---|
| Codex events lack sufficient detail | Validate recordings early and expose unsupported assertions |
| Different permission models weaken comparisons | Require equivalent enforceable restrictions |
| Model updates invalidate historical comparisons | Record model and harness metadata |
| Existing fixtures favor Claude execution patterns | Review every case for harness-specific assumptions |
| Full-suite execution becomes expensive | Automatic selection, dry runs, and independent confirmation |
| Adapter extraction changes Claude behavior | Establish compatibility tests before extraction |
| Shell commands obscure action ordering | Require observable evidence and reject ambiguous ordering claims |
| Coverage exclusions hide regressions | Version-controlled inventory with validation |
| Combined findings break existing triage | Preserve the existing Claude findings contract |

## Task checklist

- [x] **1. Establish compatibility evidence.** Extend `scripts/test_evals.py` with characterization tests for existing Claude behavior. Add sanitized Codex JSONL recordings under `evals/recordings/`, covering routing, shell commands, file changes, completion, and errors. Document observable limitations.
- [x] **2. Define shared execution interfaces.** Create `scripts/eval_harness.py` with `Harness`, `Configuration`, `Invocation`, `EventParser`, normalized action types, and shared run-result structures. Define evidence capability reporting and unsupported-assertion handling.
- [x] **3. Implement harness selection.** Create `scripts/eval_selection.py` with affected-path classification, base/head platform-link resolution, union semantics, exemptions, and selection reasons. Add tests for additions, removals, renames, untracked changes, and platform-specific modifications.
- [x] **4. Extract the Claude adapter** (blocked by 1, 2). Move Claude configuration, authentication, invocation, environment setup, stream parsing, and routing detection from `scripts/run-evals.py` into `scripts/eval_claude.py`. Preserve existing recording verdicts.
- [x] **5. Implement the Codex adapter** (blocked by 1, 2). Create `scripts/eval_codex.py` with isolated configuration, API-key authentication, CLI invocation, JSONL parsing, permission handling, evidence normalization, and capability detection. Verify against recorded streams.
- [x] **6. Extend case loading and assertions** (blocked by 2). Modify `load_routing()`, `load_behavior()`, `assertion_problem()`, `check_assertion()`, and `judge()` in `scripts/run-evals.py`. Implement effective per-harness cases, normalized matchers, additive overrides, and explicit unsupported results.
- [x] **7. Migrate cases and establish coverage** (blocked by 4, 5, 6). Review every entry in `evals/routing.yaml` and every `evals/behavior/*/case.yaml`. Preserve existing behavioral intent, add applicable overrides, record red proofs, and create `evals/coverage.yaml` with validation against supported evidence.
- [x] **8. Integrate execution and CLI selection** (blocked by 3, 4, 5, 6). Update `preflight()`, `eval_sides()`, `run_one()`, `run_all()`, `evaluate()`, `run()`, and `main()` in `scripts/run-evals.py`. Add new CLI options, shared concurrency limits, isolated execution, dry runs, and the Codex credential placeholder in `.env.example`.
- [x] **9. Implement combined scoring and reports** (blocked by 7, 8). Extend `rows_of()`, `render_report()`, `findings_of()`, and `exit_code()` with independently scored harness results, coverage classifications, cross-harness comparisons, compatible Claude findings, and versioned report markers.
- [x] **10. Update PR validation** (blocked by 3, 9). Modify `scripts/check-eval-report.py` and `.github/workflows/eval-report.yml` to derive required harnesses, validate report coverage, preserve exemptions, and reject incomplete reports.
- [x] **11. Complete offline integration verification** (blocked by 7, 9, 10). Extend `scripts/test_evals.py` to cover adapter parity, unsupported evidence, isolation, authentication boundaries, interruption cleanup, independent confirmation, findings compatibility, and report enforcement. Run the validator and existing eval and prose test suites.
- [x] **12. Establish the baseline and document operation** (blocked by 11). Run live acceptance tests, publish the sanitized baseline under `evals/baselines/`, and update `AGENTS.md` and `README.md` with the CLI, authentication, selection rules, case schema, coverage policy, and report interpretation.

## Definition of done

The implementation is complete when:

- Both harnesses independently evaluate base and head revisions.
- Every existing case has an explicit applicability decision.
- Equivalent behavior is measured through equivalent expectations.
- Unexpected coverage loss fails validation.
- Existing Claude regression semantics and triage compatibility are preserved.
- Combined reports identify cross-harness differences.
- PR validation enforces affected-harness coverage without model calls.
- Offline tests pass.
- Initial live baselines are recorded.
- Shared skill behavior remains unchanged.
