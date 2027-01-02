# Agent Suite Architecture and Distribution

Approved December 31, 2026. Revised January 1, 2027 after review. Implementation spans `crallen/agent-suite`
and `crallen/dotfiles`. This document in agent-suite is authoritative for both.

## 1. Goals and architectural principles

Make agent-suite independently installable at a reproducible Git revision.
Let a developer test a working checkout in one harness while the others keep
using a known-good revision. Move installation knowledge into the suite so
adding a skill requires no corresponding package edit in dotfiles. Preserve
existing machines during migration. Separate the eval runner's responsibilities
while keeping its observable behavior.

### Context and ownership

Today dotfiles pins the suite as a submodule. The same checkout supplies live
skills and serves as a development workspace. Its branch changes reach installed
harnesses immediately. In the reviewed dotfiles history, 21 of 30 first-parent
commits bumped the suite. Dotfiles also tracks an individual link for each
Codex platform skill. In the reviewed checkout every one resolved correctly.

Two failures reproduced in a disposable dotfiles checkout guide the migration.
With the source missing, `scripts/links.py --relink` removed a package link
before failing. With a real file blocking one Codex skill, `make relink`
reported a conflict but exited successfully, and the subsequent check passed.
The live check sampled only the first Codex skill.

| Owner | Responsibilities after migration |
|---|---|
| agent-suite | Canonical skills, platform membership, agents, indexes, suite hooks, configuration defaults, installation and recovery, version activation, development overrides, evals |
| dotfiles | Committed revision pin, bootstrap, machine selection, personal configuration packages, ordinary Stow operations and T3 Code service |
| Local user and harness | Personal settings, credentials, plugins, bundled skills, extensions, history, caches and runtime state |

Keep the canonical skill tree and platform views described in
[AGENTS.md](../../AGENTS.md), [ADR 0003](../adr/0003-skills-are-the-only-invocable-unit.md)
and [ADR 0004](../adr/0004-workflow-skills-chain-by-name.md). Derive membership
from those views. Keep Make as the dotfiles interface. A standard-library
Python CLI lets standalone users install without Make, Stow, uv or model CLIs.

An exact pin allows batched upgrades without a release registry or automatic
tracking of main. Immutable versions make offline rollback possible. Per-harness
overrides preserve independent review environments. Retaining the submodule
would retain nested Git operations. Copying files into every harness would
duplicate ownership and complicate rollback.

### Success and exclusions

A clean machine can install the exact pin. An existing machine can migrate
without losing work, settings or extensions. Reinstalling a healthy revision
changes no managed content. Failed upgrades recover the last working state.
Each repository validates its responsibilities independently.

Leave skill behavior, harness rosters, scoring rules, model selection and
authentication policy unchanged. The one exception is how suite-maintenance
workflows locate a suite checkout, which tasks 15 and 19 adapt to the new layout. Exclude new harnesses, registry publishing,
scheduled updates, credential management, personal settings synchronization,
and replacement of Stow for unrelated packages.

## 2. Installation architecture

### Storage and activation

Support Linux and macOS without elevated privileges. Use Git and Python 3.12+
for installation, consistent with the suite's Python scripts. Honor absolute
`XDG_DATA_HOME`, `XDG_STATE_HOME` and `XDG_CACHE_HOME` settings. Default to
`~/.local/share`, `~/.local/state` and `~/.cache` respectively.

| Location | Contract |
|---|---|
| `~/.local/bin/agent-suite` | Stable launcher with a recovery path independent of `current` |
| `$XDG_DATA_HOME/agent-suite/versions/<sha>` | Complete, immutable runtime content from one verified commit |
| `$XDG_DATA_HOME/agent-suite/current` | Symlink selecting the stable version |
| `$XDG_DATA_HOME/agent-suite/cli` | Symlink selecting the version whose installer the launcher runs, independent of `current` |
| `$XDG_DATA_HOME/agent-suite/active/<harness>` | Symlink to `current` or an explicit development checkout |
| `$XDG_STATE_HOME/agent-suite` | Versioned ownership manifest, lock, transaction journal, private migration backups, activation history and overrides |
| `$XDG_CACHE_HOME/agent-suite` | Disposable Git and download cache |

Keep the installed CLI and recovery implementation available independently
of the bootstrap checkout, cache and stable content link. Every version
exports its installer modules and a tracked `install-meta.json` holding
only the minimum and maximum state schema it reads and writes. The installer
revision is the verified SHA recorded at materialization in the version
directory name and manifest. The launcher reads that file without importing
candidate code. Stage
CLI updates with the transaction and retain the previous working recovery
code until verification completes. Reject incompatible state formats before
mutation. Pruning protects the `cli` target, `current`, and any journal writer.

Canonicalize `HOME` and each XDG root once, resolving symlinks in their own
components, such as macOS `/var` or a symlinked `/home`. Ancestor checks
reject symlinks only in components below those canonical roots.

For example, `~/.codex/skills/architecture` points through
`active/codex/platforms/codex/skills/architecture`. In stable mode
`active/codex` resolves through `current` to the installed revision. Its
platform link resolves to `skills/architecture` inside that revision. Keep
the activation path in the installed link instead of flattening it to the
current commit. Reconcile membership when a revision changes.

All stable harnesses share `current`. Any operation that changes `current`
plans, validates and reconciles every installed stable harness, not only
those named by `--harness`, and blocks on a conflict in any of them.
`--harness` selects which harnesses to install, uninstall or repair. It
never lets stable harnesses diverge in revision.

### Harness adapters

| Harness | Suite-managed entries |
|---|---|
| Claude Code | `~/.claude/CLAUDE.md`, agents, canonical skills, suite-required hooks and settings defaults |
| Codex | `~/.codex/AGENTS.md` and individual entries under `~/.codex/skills` from the Codex platform view |
| Antigravity | Four whole-entry links, `AGENTS.md`, `skills`, `hooks` and `hooks.json`, under a real `~/.gemini/config` |

Adapters describe desired entries. Reconciliation, mutation and verification
are shared. Use whole-directory links only for exclusively managed content.
Keep harness-owned directories real and manage individual children when
personal content coexists. Preserve Codex `.system` and unrelated skills.
A collision at a required name blocks the plan. Never claim the entire
Gemini configuration directory. Preserve machine-local Claude output styles.

Claude needs a real `~/.claude/skills` even on a fresh machine. Link each
canonical skill individually, excluding `synced/`, `.trash/` and unknown
children. Claude writes to these locations. They belong to the user across
upgrades, rollback, uninstall and pruning. Keep `~/.claude/agents` real too
and link suite agent files individually. Test writes to both directories.
Seal version files and directories against writes after staging. Verify that
Antigravity hooks run without writing bytecode into the version directory
and that pruning can remove only verified inactive versions.

### Ownership and transaction rules

Record destination, harness, entry type, expected link target, revision or
development source, and created or adopted origin in a versioned JSON
manifest. Record enough information to verify both the literal link and
the resolved destination. A manifest entry alone never authorizes deletion.

| Observed state | Required action |
|---|---|
| Missing expected entry | Plan creation |
| Correct managed entry | Leave untouched |
| Dangling managed link with verified ownership | Repair only with a valid source |
| Removed upstream entry | Remove only its verified managed link |
| Recognized legacy topology | Adopt under Section 4 |
| Real file, unknown link or manually redirected managed link at a required path | Stop and identify the conflict |
| Missing or incomplete inventory, corrupt ownership data or unsafe path | Stop before destructive operations and explain recovery |

Validate source roots, inventory completeness and symlink containment before
computing removals. An unavailable inventory cannot imply zero members.
Check destination ancestors and recheck ownership at mutation time. Never
follow a redirected path into unrelated content. Uninstall removes only
verified suite-owned entries for the requested scope. Preserve personal
settings, credentials, other harnesses and development checkouts.

1. Serialize mutations with an operation lock. Detect unfinished transactions
   before starting another change. Read-only diagnostics report recovery needs.
2. Resolve and validate the source, then compare desired, recorded and actual
   state for every selected harness. Produce a deterministic plan.
3. Check every conflict before writing destinations. A dry run stops here and
   leaves activation, ownership, lock files and installed content unchanged.
4. Persist recovery information before each mutation. Stage replacements on
   the destination filesystem and use atomic renames where supported.
5. Apply the plan and verify every managed destination against its expected
   source and final resolved path, and verify any settings file this
   transaction seeded or migrated. Missing required rules in a pre-existing
   settings file never fail the transaction. Install and update commit,
   print remediation and exit 0. `check` reports the gap and exits 1.
6. After verification, commit the manifest, history and any requested pin
   update under the journal. Release the lock once the transaction is complete.
7. On failure restore prior links, state and pin. The next mutating invocation
   recovers interrupted operations first. If recovery cannot safely finish,
   preserve the journal, identify the affected paths and stop.

For lock changes record the absolute path, before and intended after
digests, prior pin and explicit absence where applicable. Recheck the
original value and path before replacement. During recovery leave an
already-restored value alone. Restore only if the same regular file path
still holds the transaction's written value. If another edit, branch switch,
unexpected removal or redirected path conflicts, preserve it and the journal,
exit 4 and report the mismatch. Test crashes before and after replacement
and a user edit between the crash and recovery.

The `current` switch is atomic. A change spanning multiple directories and
the dotfiles pin requires journaled recovery. Do not promise simultaneous
visibility across all destinations.

### CLI contract

| Command | Behavior |
|---|---|
| `agent-suite install` | Install selected harnesses from the requested revision, adopting verified legacy entries |
| `agent-suite status` | Report mode, expected and actual revisions, health and pending recovery |
| `agent-suite check` | Verify every selected destination and applicable configuration requirement without repair |
| `agent-suite repair` | Reconcile managed content against its active source |
| `agent-suite uninstall --harness codex` | Remove verified Codex integration while retaining personal content |
| `agent-suite update`, `rollback`, `versions`, `prune` | Manage stable revisions under Section 3 |
| `agent-suite dev enable codex --source "$PWD"`, `dev disable codex`, `dev status` | Manage or display per-harness overrides |

Support repeatable `--harness` selection, `--dotfiles-root` for legacy
recognition and settings migration, `--revision` for install and explicit rollback,
`--lock-file` for pinned operations, `--dry-run` for planned mutations and
`--json` for diagnostics and plans. Machine-readable output includes affected
harnesses, actions, conflicts, health and revision identities. Keep diagnostics
free of private file contents. Ordinary checks and status require no network.

| Exit | Meaning |
|---|---|
| 0 | Successful operation or healthy installation |
| 1 | Drift, validation failure or ownership conflict |
| 2 | Invalid arguments, configuration or missing prerequisite |
| 3 | Operation failed and previous state was restored |
| 4 | Recovery requires manual intervention |

Keep machine mutations within declared installer storage, selected harness
destinations and the explicitly supplied lock file. The sole migration
exception is the verified legacy Claude settings file under the explicit
dotfiles root, handled as described in Section 4. Never inspect authentication
stores. Installation checks must work without installed model CLIs.

## 3. Version management and development workflow

### Pin and bootstrap

Dotfiles tracks `agent-suite.lock` as JSON with exactly the following required
fields. The adoption PR records the actual reachable installer commit from
task 24. Never use an illustrative SHA, a branch name or a local path as the pin.

| Field | Value |
|---|---|
| `version` | Integer `1` |
| `repository` | `https://github.com/crallen/agent-suite.git` |
| `revision` | Full 40-character hexadecimal Git commit ID |

Validate schema and repository identity before fetching or executing code.
Resolve branches or tags to exact commits before materialization. Verify
the fetched commit against the requested SHA. A matching SHA identifies
content. Trust comes from the approved repository's default branch. When
a revision is fetched, the bootstrap and version store verify it is an
ancestor of the freshly fetched upstream default branch before executing its
installer or activating its content. Reject fork-only or unreachable commits,
since the host may serve them through the parent URL. Fetch with history
retained, full or `--filter=blob:none`, never `--depth`.

Record the result as provenance for each retained version in the state
manifest under `$XDG_STATE_HOME/agent-suite`, keyed by SHA, never inside the
sealed version directory: `upstream` after a passing ancestry check, `local`
for any export from a local checkout. A later passing check upgrades `local`
to `upstream`. Local
exports skip the ancestry check and are the owner's own trust decision,
including the default `install.py install` and CI merge commits. Offline
reinstall, rollback, `check` and `status` accept a retained version on its
recorded provenance without network access. A `local` version needs a
passing ancestry check before any `--lock-file` operation may write or
accept it as a pin. Test upstream, local and offline-rollback cases.

Standalone bootstrap from an independent checkout:

```sh
git clone https://github.com/crallen/agent-suite.git
cd agent-suite
python3 scripts/install.py install
```

Use the committed revision of the bootstrap checkout unless an explicit
revision is supplied. Record the choice and its `local` provenance when no
lock file is supplied.
Export tracked runtime inputs and preserve valid internal links. Exclude
Git metadata, development artifacts, private files and eval results. Never
copy the working tree wholesale. Verify the installed CLI and content still
work after deleting the disposable bootstrap checkout and cache.

Dotfiles bootstrap after migration:

```sh
git clone git@github.com:crallen/dotfiles.git
cd dotfiles
make install
```

Read `packages.local` or the `PACKAGES` override first. With no harness
selected, skip suite download and installation. Otherwise use the exact
pin, retrieving its verified installer in temporary storage when needed.
Delegate with the selected harnesses and known dotfiles root. Continue with
ordinary packages and selected services. Normal installation never moves
the pin or requires a recursive clone.

### Which installer runs

Keep bootstrap entry scripts parseable on older Python 3 interpreters.
Check for Python 3.12 before loading installer modules. On failure exit 2
with setup instructions. Make invokes the installed launcher by absolute
path, including before shell configuration puts it on PATH.

- For standalone installation, export the selected commit and run its
  installer and launcher payload. Never bundle uncommitted working files.
- The pin selects content independently of CLI revision. For fresh installs
  use its verified installer. On reinstall the installed launcher checks
  state compatibility before dispatch. If the pinned installer supports
  current state, use it. Otherwise retain the installed compatible CLI to
  activate only the verified pinned content. If neither can safely perform
  the operation, stop before changes.
- For updates the installed CLI resolves the default branch once, verifies
  ancestry as above and stages the candidate. Dry runs and previews are
  computed by the installed CLI from the candidate's static metadata and
  platform views and never execute candidate code. A real update delegates
  the transaction to that exact verified candidate. Pass the resolved SHA
  through the handoff.
- Check, repair, status and rollback use the installed CLI. Rollback switches
  suite content and any supplied pin while retaining the compatible recovery
  CLI. Reject incompatible install or update requests
  before any mutation. Verify support for retained rollback targets before
  promoting a new CLI. Test interrupted CLI replacement and state migration
  with two distinct installer versions and an empty cache.
- Before mutations retain the exact verified installer writing the journal
  outside the cache. A stable journal header identifies that revision. On
  restart the launcher dispatches recovery to that writer before normal
  version selection. The header also records a digest of the writer's
  exported tree, which the launcher checks before running it. Never prune
  it during recovery. If unavailable or unverifiable, preserve the journal
  and exit 4.

### Upgrades, rollback and retention

`make update` delegates to `agent-suite update --lock-file ./agent-suite.lock`.
`make update DRY_RUN=1` previews the same plan. Resolve the upstream default
branch once, compare pinned, installed and candidate revisions, and show
changed skill membership, affected harnesses, preserved overrides and
conflicts. A healthy unchanged installation is a no-op.

Stage and validate the candidate before activation. Reconcile stable harnesses,
preserve development overrides, verify active content and update the pin only
after successful verification. Failure to write the pin also rolls back the
activation. Never stage, commit or push the lock file automatically.

`agent-suite rollback` restores the previous successful stable activation.
`rollback --revision <sha>` selects a specific retained version. `make rollback`
also restores the corresponding pin through the same transaction. Reconcile
membership in both directions. Rollback must work offline for retained
revisions and preserve development overrides.

Retain the active and two previous successful stable revisions by default.
`versions` identifies installed and protected revisions. `prune --dry-run`
previews cleanup and `prune` removes only verified unused versions. Protect
anything active, referenced or needed for recovery. Never prune a development
checkout or couple cleanup to upgrade success.

### Per-harness development

Each harness is uninstalled, stable or in development. Stable is the default
for newly installed harnesses. Enable development only after validating the
explicit working checkout. The installer never resets, cleans, changes
branches in or otherwise writes to that checkout.

```sh
cd ~/projects/agent-suite
agent-suite dev enable codex --source "$PWD"
agent-suite repair --harness codex
agent-suite dev disable codex
```

Edits to existing linked skills become visible immediately. Changes in membership
require reconciliation. Disabling the override removes verified development-only
links and restores the latest stable membership. Neither action changes the pin.
Other harnesses stay on their selected sources during edits and branch switches.
Warn on enable when the checkout relies on Git data inside the parent
dotfiles repository. Show the resolved Git directory and relocation guidance.

Report pinned and installed revisions, retained version count, each harness's
mode, resolved revision and health, development paths and uncommitted changes.
Distinguish pin drift, missing content, new or removed links, ownership conflicts,
broken overrides and incomplete transactions. Query upstream only when explicitly
requested. Report a missing or invalid checkout and offer an explicit return
to stable. Never silently fall back or replace an override during an upgrade.

## 4. Migration and dotfiles integration

### Rollout

1. Publish the standalone installer in agent-suite while the existing dotfiles
   arrangement remains usable. Rehearse against temporary legacy installations.
2. Add the pinned bootstrap and Make delegation in dotfiles while the submodule
   and package links are still available. Stop Stow managing adopted entries
   in the same transition. Keep unrelated package content working.
3. After migration checks pass, remove tracked legacy links, the Git pointer,
   the submodule registration and obsolete repair code. Retain legacy detection
   in the installer for machines that skip the transitional revision.

Do not require simultaneous merges. The installer commit must be reachable
before dotfiles adopts it. Removing tracked metadata must never remove a
user's checkout or its Git data. Detect existing local work and report its
location. Do not run forced submodule cleanup. Document preservation and
independent checkout setup before retirement.

### Preserve local work before the retirement pull

Ship the following procedure with adoption, before the retirement commit
can reach a machine. Include it in release and upgrade instructions for
users skipping adoption. A post-pull installer cannot protect files that
Git has already removed.

1. Before pulling retirement, inspect `git status` and `git rev-parse
   --absolute-git-dir` inside the checkout. Check local branches, stashes,
   other worktrees, untracked work and ignored runtime directories. A
   `.git` file pointing into the parent's modules directory is a dependency
   on the parent even when the checkout looks clean.
2. Preserve an independent private backup of the checkout and Git data
   before changing either. Keep it outside Stow and version storage. Create
   an independent clone without shared objects, transfer local refs and
   any unpublished changes, and verify commit IDs, local work and runtime
   data before proceeding. Stop for manual preservation if anything is
   unaccounted for. Never publish private files or move authentication data
   into Git. Point development overrides at the verified independent clone.
3. Use `git -c submodule.recurse=false pull --no-recurse-submodules` for
   the transition. Rehearse with local recursion defaults both on and off.
   For retirement authors, remove only the index entry with
   `git rm --cached -- agent-suite` and edit `.gitmodules` explicitly.
   Prohibit working-tree removal, deinitialization and Git metadata cleanup.
4. Leave any remaining nested checkout and modules directory untouched.
   Report the paths for owner review. Ignore the residual `/agent-suite/`
   directory in dotfiles after retirement to prevent accidental restaging.
   Test both a clean checkout and one with unpushed and untracked work.

### Recognition and preservation

Use the explicit dotfiles root, the selected harness destination and the
expected legacy relative link chain as evidence. The old package links
passed through `claude/.claude`, `codex/.codex` or
`antigravity/.gemini/config` into `agent-suite`. Check the literal first hop
even if the tracked intermediate link disappeared. Check each remaining hop
against the legacy mapping. Reject unexpected redirects. A filename or
missing target alone proves nothing.

Before adoption show the proposed changes in the normal install output.
Keep automatic migration for proven ownership and support a separate dry
run. Report dangling links for unselected harnesses without adopting them.

Inspect ancestors without following them first. A folded Stow layout
redirects an entire harness root or config directory into a package.
Refuse it before traversal or mutation, including folded `~/.codex`,
`~/.claude`, `~/.gemini` and `~/.gemini/config`. Report the offending link
and document manual recovery. Stop the harness, privately preserve local
state, replace only the verified root link with a real directory and restore
personal entries there. Leave suite entries for the installer to create.
Move the preserved runtime files out of the dotfiles package, keeping the
private copy, so Stow cannot reinstall or conflict with them. Then retry a
dry run. Test a folded root containing synthetic runtime files. Never scan
or transfer a folded root's credentials automatically.

A verified legacy Claude skills or agents link is a special migration case.
A child is managed only if the legacy checkout's committed `HEAD` tree
(`git ls-tree HEAD`) contains it: a skill directory by its tracked
`SKILL.md`, an agent by its tracked file. Untracked, ignored and staged but
uncommitted children, including `synced/` and `.trash/`, are unmanaged. If
that commit is unavailable, treat ownership as unverified. Test staged
additions and deletions.
Before replacing the link with a real directory, inventory the names of
unmanaged children. Preserve them in place and
stop with explicit manual relocation instructions if any are present or
the old contents cannot be verified. Stop the whole selected plan before
any harness changes. Make must skip subsequent Stow and service steps.
On a skipped transition the retired package no longer holds these links, so
they dangle and cannot be verified. They fail closed with relocation
instructions naming any residual `<dotfiles>/agent-suite/skills` and
`agents` paths. Other harnesses, and `~/.claude/CLAUDE.md`, still adopt
automatically once the Claude links are resolved.

For manual relocation, quit Claude, privately back up the unmanaged children
and move only the legacy directory symlink aside. Create the real directory
at the old link path. Restore the preserved children there, leaving canonical
suite entries for the installer. Verify the restored data and retry the
dry run before installation. If the old data cannot be located, recover it
first. Treat the resulting real directory containing only personal entries
as a fresh mixed directory. Never adopt or delete those children. Verify
their survival after pruning.

Recognize fresh, complete, partial and previously migrated states. For stale
Codex links absent from current membership, require verified legacy ownership
before removal. If proof is insufficient, leave the destination unchanged
and report the conflict. Validate the new source before acting even when
the old submodule is unavailable. Keep the old repair path fail-closed when
its source is missing.

For Claude, preserve personal output styles, plugins, marketplaces, history
and unrelated extensions. If `~/.claude/settings.json` is a verified link
to the old machine-local package file, or is absent while that package file
exists, preserve its contents in a local file at the harness destination
written with mode 0600. Never seed defaults over an existing package file. Stage and verify
the replacement before switching. Keep the original source through successful
migration. Journal whether the live destination was absent or a link to
the package file, and on failure restore exactly that prior state. Test
interruptions in both layouts. Before committing migration,
verify a private backup outside the package at
`$XDG_STATE_HOME/agent-suite/backups/<transaction>/settings.json`
(directory mode 0700, file mode 0600). Retire the package copy only after
verifying both the backup and live file and rechecking the original identity
and contents. Retiring the package copy is a journaled step whose rollback
restores it from the verified backup. If the package copy or live file
changes after the live write, preserve both and the journal, and exit 4.
Report the backup location. Never prune it with suite versions.
A documented return to legacy Stow must preserve newer live edits, restore
the package file and link explicitly, and verify them before restowing. Stop if its target is unavailable.
Never print settings contents or place them in Git, version storage, reports
or the journal. Use synthetic data in tests.

Seed absent settings from `platforms/claude/settings.json.example`. Validate
required deny rules and hooks by event, matcher and command. Report missing
requirements with remediation without overwriting existing preferences.
Keep the settings operation separate from authentication stores.

For Codex, reconcile every selected platform skill alongside personal and
bundled skills. Leave runtime configuration, plugins, authentication, memory
and sessions alone. For Antigravity, preserve unrelated Gemini content and
verify all four suite entries, including hooks.

### Dotfiles interface

| Target | Contract |
|---|---|
| `make install` | Bootstrap, automatically migrate and install selected harnesses, then apply remaining packages |
| `make check` | Validate pin, integration and all selected installed destinations |
| `make status` | Combine package and service status with suite health and overrides |
| `make update` / `make rollback` | Explicit stable change with lock file update |
| `make repair` | Reconcile selected suite entries |
| `make relink` | Compatibility alias for repair and applicable Stow restowing |
| `make hooks` | Configure dotfiles hooks independently of the suite checkout |
| `make help` | Document available operations |

Preserve `make install PACKAGES="codex zsh starship"` and machine-local
selection. Keep the three harness names as selectors even when no Stow
package remains. Keep GNU Stow for ordinary packages and personal styles.
Propagate every delegated failure, including Stow conflicts. Keep bootstrap
limited to fetching, verifying and dispatching per Section 3.
Task 26 replaces the parent pre-commit dependency on submodule contents with
offline staged-pin schema and repository checks, keeping the existing chaining
to a clone-local hook. Document independent developer hook setup in agent-suite.

During adoption exclude `codex` and `antigravity` from `STOW_PKGS`.
Restrict Claude Stow operations to personal content using
`claude/.stow-local-ignore` with the default exclusions preserved plus
anchored exclusions for `.claude/settings.json`, `.claude/skills`,
`.claude/agents` and `.claude/CLAUDE.md`. Keep these rules for repeat
installs and rollback. Test actual Stow install and restow with legacy
entries present, then removed, and verify personal styles still resolve.
Create selected harness roots as real directories before Stow runs.
For a separate Claude restow require a verified real root first. Never
stow Claude after skipped or failed harness setup.

Keep the dotfiles ignore rules for `codex/.codex/`, `antigravity/.gemini/` and
`claude/.claude/settings.json` after retirement, because a formerly folded
root may leave credentials in those package paths. Drop only the negations
for tracked suite links. Test with a synthetic `auth.json`.

The dotfiles pre-commit hook validates only the staged pin schema and
repository identity offline. It must work before installation and while a
development override is active. Local pin drift is at most a warning there.
`make check` separately validates installation health and fails on unexpected
stable drift. Verify overrides against their declared sources.

### Migration acceptance

Test in disposable homes and Git repositories. Cover fresh install, complete
legacy layout, skipped transition with dangling intermediate links, missing
source, partial machine selection, no selected harnesses, pre-existing local
work, personal and bundled skills, real file conflicts, redirected links,
synthetic personal settings, interrupted settings replacement, recovery,
repeat migration, one missing skill, Stow failure and standalone operation.
Verify the actual destination of every selected entry. Refuse unsafe writes
and preserve unrelated content byte for byte. Rehearse before retirement.

## 5. Eval runner architecture

### Responsibilities and dependencies

Preserve the executable `scripts/run-evals.py`, its inline dependencies and
all public flags. Use ordinary Python modules under `scripts/`. At review
the runner had 1,565 lines and `test_evals.py` had 2,590. The objective is
independent changes and tests for each responsibility, with no file-size target.

| Module | Owns |
|---|---|
| `eval_cases.py` | YAML loading, overrides, prompt adaptation, filtering and case IDs |
| `eval_fixtures.py` | Fixture validation, scratch repositories, Git preparation and overlays |
| `eval_assertions.py` | Schema checks, action and native matchers, shell assertion coordination and verdicts |
| `eval_results.py` | Shared `Outcome`, `RunEvidence`, call subject formatting, `SetupError`, `redact()` and shared constants such as `HARNESSES` and the timeouts, depending only on harness contracts and the standard library |
| `eval_scoring.py` | Rates, rows, statistical tests, classifications, confirmation decisions and exit policy |
| `eval_reporting.py` | Comparisons, Markdown, findings JSON, confirmation presentation and markers |
| `eval_execution.py` | Processes, streams, shared concurrency, timeouts, cancellation and cleanup |
| `eval_runner.py` | Preflight, plans, base and head coordination, individual runs and confirmation scheduling |
| `run-evals.py` | Parse arguments, delegate, write requested outputs and return exit status |

Retain `eval_harness.py` for shared evidence and contracts, `eval_claude.py`
and `eval_codex.py` for adapters, `eval_coverage.py` for inventory validation,
`eval_selection.py` for affected paths, `eval_mutations.py` for filesystem
evidence, and `eval_sandbox.py` for isolation. Preserve `prose_score.py`
and `check-eval-report.py` as distinct tools.

Adapters produce evidence. Assertions consume it and produce verdicts.
Scoring consumes verdicts without accessing files, credentials or processes.
The runner schedules additional executions according to scoring decisions.
Reporting consumes results without changing them. Execution manages processes
without judging behavior. No lower module imports the CLI.
Define `Results` beside `Row` in scoring. Reporting consumes those types
through a runner-built report context carrying case and harness metadata,
the suite root, the routing timeout and a redaction function bound to all selected plans' auth values. Keep
raw auth values out of serialized context. Apply redaction to Markdown,
JSON findings and error details. Never import runner plans in reporting, and
never shell out to Git from it.
Move `_call_subject()` with `RunEvidence.of()` so assertions and reporting
can both use it without importing one another. Test each extraction in a
fresh interpreter before moving to the next module.
Remove temporary compatibility imports after migration.

### Compatibility and verification

Keep the command line, defaults, case schema, fixtures, inventory decisions,
routing windows, evidence requirements, normalized actions, isolation,
confirmation semantics, thresholds and exit codes. Preserve ChatGPT sign-in
by default and explicit API-key billing. Preserve version 2 report markers,
Claude triage JSON, PR enforcement, and the distinction between behavioral
failure, unavailable evidence, unsupported capability and infrastructure error.

Use `test_eval_<area>.py` for each extraction and `test_evals.py` for CLI and
integration behavior. Move reused recording loaders and builders to shared
test support. Ordinary tests import implementation modules directly. Preserve
CI discovery and update affected-path rules as each shared module lands.

1. Before extraction, freeze sanitized expected results from the original
   runner. Replay identical evidence and compare verdicts, rates, confirmation
   decisions, classifications, exits, reports and findings. Normalize only
   documented variable metadata. Include positive and negative evidence,
   ambiguous ordering, unsupported assertions, timeouts and errors.
2. Run the complete offline suite without model CLIs, plus configuration,
   spelling and report validation. Test import direction and interruption
   cleanup. Ensure all new shared production modules select both harnesses.
3. Compare both harnesses against the pre-refactor suite using the final
   runner. Use the actual commit immediately before extraction as `BASE`.

```sh
scripts/run-evals.py --base "$BASE" --harness all --runs 3 --jobs 4 \
  --out evals/triage/refactor-report.md \
  --findings evals/triage/refactor-findings.json
```

The [PR #52 baseline](../../evals/baselines/2026-12-30-multi-harness.md)
recorded Claude at 75 pass, 6 fail and 1 unstable. Codex had 46 pass, 2 fail,
1 unstable, 25 unsupported and 8 N/A. Neither showed confirmed regressions.
These counts are context, not exact live targets. Investigate confirmed
regressions and unexpected coverage loss. The live run uses one implementation
on both sides, so only deterministic old-versus-new replay proves runner parity.

Verify isolation with conflicting installed, pinned and development content.
Only the requested suite revisions may supply skills to evals. Preserve
authentication handling and keep the doctor audit explicitly tied to the
installed Claude revision. No model calls in CI. Exclude new behavioral cases,
providers, scoring changes and skill rewrites from this refactor.

## 6. Implementation plan and task graph

### Integration and delivery

Use one integration branch per applicable repository and phase, with focused
commits and reviewable PRs. This cross-repository plan extends the usual
single-branch `implement-spec` workflow. Keep each intermediate merge usable.
Merges remain the repository owner's decision. Carry dependency evidence,
including the exact accepted installer commit, across repository transitions.

| Order | Repository | Proposed PR |
|---|---|---|
| 1 | dotfiles | `fix(installation): make suite reconciliation safe and verifiable` |
| 2 | agent-suite | `feat(installer): add standalone harness installation` |
| 3 | agent-suite | `feat(installer): add versions, development overrides and migration` (3A and 3B) |
| 4 | dotfiles | `feat(agent-suite): migrate to standalone installation` |
| 5 | dotfiles | `refactor(agent-suite): retire submodule integration` |
| 6 | agent-suite | `refactor(evals): separate evaluation responsibilities` |

Include matching docs with each repository's changes. Task 29 verifies the
combined result. Work in phase order by default. Dependencies below describe
the earliest safe start for each task. Phase 4 can proceed independently once
characterization starts.
Final isolation checks require the published installer, independently of
dotfiles retirement. Serialize extractions editing the same runner and tests.

### Task checklist

#### Phase 1 — Installation reliability (dotfiles)

- [x] **1. Characterize legacy installation.** Create `scripts/test_links.py` with disposable Git roots and homes. Exercise `scripts/links.py` and Make selection. Reproduce absent inventory, missing live links and a conflicting Stow destination.
- [x] **2. Guard reconciliation** (blocked by 1). Change `codex_expected()`, `repair()`, `stray_codex_links()` and `main()` in `scripts/links.py` to validate complete sources before any repair or removal. Distinguish missing inventory from a validated empty one. Verify that package ancestors are real directories inside the dotfiles root, and replace or remove only links whose literal target matches the legacy mapping into `agent-suite`. Test refusal for a redirected package directory and an unrelated link.
- [x] **3. Verify all live entries** (blocked by 2). Add a `--packages` argument to `scripts/links.py`, falling back to `packages.local` and then to all three harnesses. Replace the single probe in `check_live()` with exact destination checks for every selected harness. Separate package reconciliation from live verification so `--relink` only reconciles the package, and add a `--live` mode run after restowing. Test missing, dangling and wrong in-repo targets, and that one `make relink` repairs a missing live skill.
- [x] **4. Propagate failures** (blocked by 3). Fix `Makefile` targets `relink` and `update` to fail on Stow errors even if later operations succeed. Pass `--packages "$(PACKAGES)"` from `check` and `relink`, and run live verification after restowing in `relink`. Preserve the existing `install` failure exit and show Stow diagnostics on failure throughout. Test with an isolated conflicting destination.
- [x] **5. Establish dotfiles CI** (blocked by 3, 4). Add `.github/workflows/validate.yml` for isolated link and Make tests and integration checks without personal configuration.

**Gate.** Reproduce the old failures before fixes. Verify missing sources
preserve links, one missing skill fails validation and Stow failures reach
callers. Keep existing installs functional and pass dotfiles CI.

#### Phase 2 — Standalone installer (agent-suite)

- [x] **6. Define paths and state.** Create `scripts/install_state.py` for XDG paths, versioned manifests, activation records, operation locking and atomic state writes. Test malformed state and isolated homes in `scripts/test_install_state.py`.
- [x] **7. Describe harness destinations.** Create `scripts/install_harnesses.py` to derive all three adapters' desired entries from canonical and platform views. Test individual Claude skill and agent links, writable runtime children, membership and mixed personal directories in `scripts/test_install_harnesses.py`.
- [x] **8. Plan reconciliation** (blocked by 6, 7). Create `scripts/install_plan.py` to compare desired, actual and owned entries. Test deterministic dry runs, conflicts, redirected ancestors, missing sources and verified removals in `scripts/test_install_plan.py`.
- [x] **9. Apply and recover plans** (blocked by 8). Create `scripts/install_transaction.py` to lock, journal, recheck ownership, atomically replace, verify and recover entries. Inject interruptions at every mutation stage in `scripts/test_install_transaction.py`.
- [x] **10. Manage defaults** (blocked by 7). Create `scripts/install_settings.py` for absent-file seeding and required deny-rule and hook checks. Test preservation of synthetic personal settings in `scripts/test_install_settings.py`.
- [x] **11. Implement the CLI** (blocked by 9, 10). Add `scripts/install.py` with install, check, status, repair, uninstall, selection, dry runs, JSON and exit codes. Exercise the public commands in `scripts/test_install_cli.py`.
- [x] **12. Bootstrap the standalone installation** (blocked by 11). Add `scripts/install_bootstrap.py` and connect it to `scripts/install.py`. Define `install-meta.json`, version provenance and the `cli` pointer from Sections 2 and 3. Check the Python minimum, export a verified local commit, stage its protected launcher and initial stable links, and prove operation after removing the bootstrap checkout.
- [ ] **13. Verify complete installs** (blocked by 12). Add `scripts/test_install_integration.py` covering fresh and partial installations, conflicts, unmanaged content, recovery, repeated runs, uninstall and absent model CLIs.
- [ ] **14. Enforce installer CI** (blocked by 13). Extend `.github/workflows/validate.yml` to run `scripts/test_install*.py` with explicitly provisioned Python 3.12 on Linux and macOS. Test the older-interpreter diagnostic. Keep Linux-specific eval isolation checks on Linux.
- [ ] **15. Document standalone use** (blocked by 12). Update `README.md` and `AGENTS.md` with prerequisites, installation, checks, ownership, repair, removal, recovery and independent developer hook setup. Update `platforms/claude/agents/skill-reviewer.md`, `skills/skill-review/SKILL.md`, `skills/eval-triage/SKILL.md` and `skills/skill-builder/reference/codex.md` so suite-maintenance workflows use the working directory's Git root only when it is a recognized suite checkout, with `skills/`, `platforms/claude/` and `scripts/validate-config.py` present, and otherwise stop with a message that they need a checkout, before running scripts or writing files. Test invocation from an unrelated Git repository. Carry an eval report or `evals: n/a` line for these edits. Record the move from submodule to pinned immutable versions as an ADR in `docs/adr/`, and define pin, stable, activation and development override in `CONTEXT.md`.

**Gate.** Before merge, verify with the installed Claude CLI in a disposable
home that it discovers individually linked skills and agent files. Record
the CLI version and result outside CI. Install each harness without dotfiles, Stow, third-party Python
dependencies or model CLIs. Verify idempotence, ownership protection,
recovery and independent operation. Pass installer, configuration and eval tests.

#### Phase 3A — Versions and development (agent-suite)

- [ ] **16. Build the revision store** (blocked by 12). Add `scripts/install_versions.py` for Git retrieval, SHA verification, cache reuse and immutable materialization. Reuse the local export from `install_bootstrap.py`. Test unavailable and mismatched commits.
- [ ] **17. Implement stable transitions** (blocked by 16). Extend `install_versions.py`, `install_state.py` and `install_transaction.py` under `scripts/` for stable activation, per-harness links, history, offline rollback and protected pruning.
- [ ] **18. Implement pin handling** (blocked by 16). Create `scripts/install_lock.py` with schema, repository and revision checks plus staged atomic pin replacement. Test invalid pins, failed writes and hash-guarded recovery after external pin changes.
- [ ] **19. Add development overrides** (blocked by 15, 17). Create `scripts/install_dev.py` to validate sources, enable, reconcile, diagnose and disable per-harness overrides. Test nested Git directory warnings, branch changes, dirty and missing checkouts, and stable upgrades. Extend the task 15 checkout discovery to fall back to the invoking harness's development override when the working directory is not a recognized suite checkout, validating it the same way. Carry an eval report or `evals: n/a` line for these edits.
- [ ] **20. Complete version commands** (blocked by 17, 18, 19). Create `scripts/install_launcher.py` for state-compatibility dispatch, handoff to a verified candidate, staged CLI promotion, and journal-header dispatch with digest checks to the retained writer. Extend `scripts/install.py` with update, rollback, versions, prune and dev operations. Integrate pin changes into recovery. Report pinned, stable and development identities in text and JSON.
- [ ] **21. Verify transitions** (blocked by 20). Add `scripts/test_install_versions.py` for failed and successful upgrades, pin restoration, offline rollback, retention, development isolation and bootstrap across CLI versions.

#### Phase 3B — Migration support (agent-suite)

- [x] **22. Recognize legacy ownership** (blocked by 8). Create `scripts/install_migration.py` for explicit root and legacy hop validation. Test folded-root refusal, existing and dangling intermediate links and ambiguous ownership in `scripts/test_install_migration.py`.
- [ ] **23. Integrate migration** (blocked by 10, 20, 22). Connect adoption to `scripts/install.py`, `install_transaction.py` and `install_settings.py`. Test migration preview, skipped transitions, blocked multi-harness plans, manual relocation and retry with writable Claude data, private settings backup and recovery, repeated adoption and preservation of local work.

**Pre-publication gate for task 24.** Require passing installer CI on both
operating systems, rehearsal with synthetic legacy layouts including folded
roots and interrupted recovery, and a security review of path traversal,
ownership, deletion, settings preservation, pin recovery and bootstrap trust.
Resolve critical and high findings before publishing. Record the tested
revision and checks in the installer PR. Dotfiles may pin only the verified
merged revision.

- [ ] **24. Publish a verified installer** (blocked by 14, 15, 21, 23). Update `README.md` and `AGENTS.md` for versions, overrides and migration, replacing submodule-based setup with standalone and pinned installation while keeping legacy migration notes. Complete review and CI. After the approved upstream merge, verify a clean fetch and record the reachable full commit for the dotfiles pin.

#### Phase 3C — Adoption and retirement (dotfiles unless indicated)

- [ ] **25. Bootstrap the pin** (blocked by 5, 24). Add `agent-suite.lock` and `scripts/bootstrap-agent-suite.py`. Test pinned retrieval, invalid sources and command delegation. Keep the legacy paths available.
- [ ] **26. Delegate harness operations** (blocked by 25). Change `Makefile` selection, install, status, check, update, rollback, repair, relink, hooks and help. Implement Section 4 exclusions in `claude/.stow-local-ignore` and `STOW_PKGS`. Remove the `seed-settings` target and its variables, leaving seeding to the installer. Replace `.githooks/pre-commit` with the offline staged-pin check in the same change, and test it with no installation and with drift. Publish the pre-pull checkout preservation and manual unfold procedures in `README.md` and `CLAUDE.md` before retirement.
- [ ] **27. Rehearse migration** (blocked by 26). Add `scripts/test_agent_suite.py` and extend `.github/workflows/validate.yml` with the Section 4 matrix. Rehearse direct migration, real restows, reversal to legacy dotfiles, and checkout relocation under both recursion settings in disposable clones. Verify local refs, untracked work and settings survive. Block retirement until these checks pass.
- [ ] **28. Retire legacy integration** (blocked by 27). Use `git rm --cached -- agent-suite` only for the gitlink. Add the residual checkout exclusion to `.gitignore` and keep the runtime ignore rules per Section 4. Remove its `.gitmodules` entry and the file if empty, tracked suite links, `scripts/links.py` and superseded tests. Update `Makefile` and CI together. Preserve checkout data and unrelated Stow files. Keep regression coverage in the replacement tests.
- [ ] **29. Verify independent operation** (blocked by 28). Check dotfiles `README.md` and `CLAUDE.md` and agent-suite `README.md` and `AGENTS.md`, hook instructions and troubleshooting against clean bootstrap and migration rehearsals. Correct remaining legacy instructions in the owning repository.

**Gate.** Verify the exact committed pin, explicit update and offline rollback,
independent per-harness development, recovery after failure and safe migration
from both previous layouts. Dotfiles must contain neither the submodule nor
a second skill inventory. Both repositories must work independently and pass CI.

#### Phase 4 — Eval runner architecture (agent-suite)

All paths below are under `scripts/` unless otherwise indicated. Keep existing
tests passing after each extraction. Register new shared production files in
`eval_selection.py` as they land and test both harnesses are selected.
Each independently run test script importing YAML directly or indirectly
must declare PyYAML in its inline uv script metadata. Each extraction moves
the tests' `patch.object` targets to the module where the patched symbol is
looked up, in the same commit, so no offline test can reach a real harness.

- [x] **30. Capture deterministic evidence.** Extend `test_evals.py` with sanitized original-runner expectations for recordings, CLI defaults, exits, verdicts, confirmation, reports and JSON. Inject synthetic credentials into result and error text and prove no sentinel reaches Markdown or either findings format. Record the actual pre-extraction revision for the final run.
- [x] **31. Extract results and scoring** (blocked by 30). First extract `Outcome`, `RunEvidence`, `_call_subject()`, `SetupError`, `redact()` and shared constants into `eval_results.py`. Define `Results` in scoring and test that neither module imports the runner. Move `Rate`, `Row`, `status()`, `gap_p_value()`, `confirmed_status()`, `rows_of()` and `exit_code()` from `run-evals.py` into `eval_scoring.py`. Move corresponding tests into `test_eval_scoring.py`.
- [x] **32. Extract reporting** (blocked by 31). Move `Report`, `comparisons()`, `render_report()`, `findings_of()` and serialization helpers into `eval_reporting.py`. Pass the runner-built metadata and redaction context. Verify redaction, Markdown, JSON and markers in `test_eval_reporting.py`.
- [x] **33. Extract execution** (blocked by 32). Move `live_process()`, `run_process()`, cancellation, cleanup, stop-handler state and shared scheduling into `eval_execution.py`. Verify concurrency, timeouts and interruption in `test_eval_execution.py`.
- [x] **34. Extract assertions** (blocked by 33). Move `assertion_problem()`, `check_assertion()`, `judge()`, matchers and assertion handlers into `eval_assertions.py`, importing process handling from `eval_execution.py`. Cover unsupported evidence and sandboxed checks in `test_eval_assertions.py`.
- [x] **35. Separate cases and fixtures** (blocked by 34). Move loaders, overrides and filtering into `eval_cases.py`. Move fixture validation, `prepare_fixture()` and `commit_overlay()` into `eval_fixtures.py`. Add `test_eval_cases.py` and `test_eval_fixtures.py`.
- [ ] **36. Extract orchestration** (blocked by 35). Move `preflight()`, `eval_sides()`, `run_one()`, `run_all()` and `evaluate()` into `eval_runner.py`. Keep CLI parsing and output in `run-evals.py`. Add `test_eval_runner.py`.
- [ ] **37. Consolidate test support** (blocked by 36). Move shared builders and loaders into `eval_test_support.py`. Update `test_evals.py`, `test_eval_coverage.py` and `test_eval_mutations.py` to import production modules directly. Audit all shared paths in `test_eval_selection.py`.
- [ ] **38. Prove deterministic compatibility** (blocked by 37). Run all offline tests, replay task 30 evidence, check CLI help, import direction, spelling, configuration and `check-eval-report.py` enforcement without model CLIs.
- [ ] **39. Verify eval isolation with the published installer** (blocked by 24, 38). Run the Section 5 live comparison and isolation checks. Record sanitized results under `evals/baselines/`. Update `README.md`, `AGENTS.md` and `scripts/doctor-audit.sh` to distinguish installed audits from isolated evals and identify the audited revision.

**Gate.** Require deterministic parity, unchanged authentication and isolation,
no circular imports, correct affected-harness selection, compatible reports
and triage, no unexpected coverage loss and no unresolved confirmed regressions.

### Review, recovery and definition of done

Review each phase against this spec. Review ownership, traversal, deletion,
bootstrap execution, revision retrieval, recovery, settings handling, credential
isolation and process execution for security where applicable. Resolve critical
and high security findings before the affected gate. CI uses temporary homes
and synthetic configuration. Keep live model calls outside CI.

Dotfiles verifies package selection, Stow behavior, bootstrap and lock
integration. Agent-suite verifies membership, reconciliation, transactions,
versions, development mode and evaluation contracts. Both exercise migration
and pin compatibility. Run these suite checks from agent-suite as applicable.

```sh
set -e
scripts/validate-config.py -q
for suite in scripts/test_install*.py; do python3 "$suite"; done
for suite in scripts/test_eval*.py; do uv run "$suite"; done
uv run scripts/test_prose_score.py
uvx typos@1.52.0
```

Before adoption, revert legacy reliability changes or keep the working legacy
integration if standalone rollout fails. After adoption, restore verified
legacy links only while their sources exist. Otherwise reinstall a known-good
managed revision. Revert individual eval extraction commits while keeping
characterization evidence. Recovery never discards local work or relies on
installer backups of credentials.

Implementation is complete when all 39 tasks and four gates pass, both
repositories' CI and reviews are complete, migration has been rehearsed,
and documented clean installation, development, upgrade, rollback and
evaluation procedures match actual behavior.
