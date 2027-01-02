# agent-suite

The agents and skills shared across Claude Code, Codex, and Antigravity.
Read this before changing anything here.

This file is repo instructions — how to work *on* the suite. It is not any harness's
operating instructions; those live in `platforms/<harness>/`.

## How this repo is structured

| Directory | Owns |
|---|---|
| `skills/` | The canonical skills, the single source of truth |
| `platforms/<harness>/` | Each harness's view of the suite, described below |
| `evals/` | Routing cases, behavior cases with their fixture repos, the CLI recordings the eval tests parse, the runner's frozen characterization output, and the prose samples that calibrate the scorer |
| `scripts/` | The installer and its launcher and tests, the validator, the eval runner and its tests, the prose scorer and its tests, the eval-report check, and the doctor audit |

The top level is canonical. A platform directory holds that harness's **view**: an
index document, skill directories symlinked back to `skills/`, and anything the
harness needs in a shape the canonical tree does not provide.

Skills are the only canonical tree. Claude Code has no skill directory of its own
because it consumes that tree whole; its index and agents are the
platform-specific part. Agent rosters are per-platform because nothing has ever
been shared between them — each harness has its own frontmatter schema, and the
two rosters have diverged in both size and membership.

An agent must earn its slot by a capability, not by a topic. If a definition only
carries a persona and preloads a skill, it is a workflow skill, not an agent
— an agent is worth its always-loaded description only when it expresses something
instructions cannot: tool restrictions the harness enforces, an MCP server,
persistent memory, or a model pin. Claude Code's roster holds to this; it is the
only harness here with a roster.

Skills are the only invocable unit ([ADR 0003](docs/adr/0003-skills-are-the-only-invocable-unit.md)).
A **workflow skill** is one the user invokes by name, `/name` or `$name`, to run a
task: it carries `disable-model-invocation: true` for Claude Code and an
`agents/openai.yaml` setting `policy.allow_implicit_invocation: false` for Codex,
so the harness enforces explicit-only invocation rather than an index asking the
model nicely. A **chain** runs several from one request: the user names each as a
step, or a workflow skill the user invoked declares one with "run the `<name>`
workflow" ([ADR 0004](docs/adr/0004-workflow-skills-chain-by-name.md)). A
**method skill** is one the model loads when its description matches. A workflow
that only wrapped one method skill is that skill, under the workflow's name.

## Editing skills

`skills/<name>/SKILL.md` is the only place a shared skill is edited. Every platform
copy is a symlink to it, so one edit lands everywhere and drift is impossible.

Every skill carries `name:` matching its directory. That single key is what lets one
file serve all three harnesses: Claude Code treats it as a display name, and Codex
and Antigravity fall back to the directory name when it is absent.

Two rules follow:

- **Never edit a platform's copy.** It is a symlink; you are editing the canonical
  file without realizing which one you changed.
- **Keep shared content harness-neutral.** No tool names, invocation syntax, or
  machinery specific to one harness in a skill's body. Frontmatter may carry keys
  one harness reads and the others ignore, such as Claude's `context:` and
  `agent:`. Anything that cannot be said neutrally belongs in a platform's index.

Harness-specific schemas live in `skill-builder/reference/<harness>.md`, so
even that skill is shared; its core stays neutral.

Sharing a skill with a platform is opt-in by existence: create
`platforms/<harness>/skills/<name>` as a symlink to `../../../skills/<name>`.
`eval-triage` is shared with no platform: it turns the eval runner's Claude
findings into a fix brief.
`wayfinder-loop` names a host's tools in its body: it runs only inside T3 Code,
which hosts Claude Code, Codex, and Antigravity, so it is linked for Codex and
Antigravity.

## Index documents

Each platform has one, and each describes only what that harness actually has.
Do not port machinery across: an index that explains an agent roster to a harness
with no agent roster spends context on an absence and invites the model to reach
for something that is not there.

Codex's is the only index with a skills table, since Claude Code and Antigravity
inject the listing from frontmatter themselves.

## Installing

[README.md](README.md#installation) is the user's guide to installing, checking,
repairing, recovering and removing the suite. Working on the suite, keep these in
mind:

- The standalone installer installs committed revisions only. An edit reaches a
  harness once it is committed and `python3 scripts/install.py install` runs again
  from the checkout; the installer never writes to the checkout. A machine set up
  through dotfiles links its submodule checkout directly, so edits there show up
  at once.
- An installed version holds only what installation and the harnesses read:
  `skills/`, `platforms/`, the installer, its launcher, `install-meta.json`,
  `LICENSE` and `NOTICE`. The validator, the evals and the doctor audit stay in
  the checkout. So the suite-maintenance workflows, `skill-review` and
  `eval-triage`, use the working directory's Git root only when it holds
  `skills/`, `platforms/claude/` and `scripts/validate-config.py`. Failing that,
  they use the checkout the invoking harness's development override
  (`active/<harness>`) points at, checked the same way, and otherwise stop with
  a message that they need a suite checkout.
- The installer is `scripts/install.py`, the `scripts/install_*.py` modules and
  the `scripts/agent-suite` launcher: standard-library Python 3.12+, with the
  entry script and launcher kept parseable by any Python 3 so an older interpreter
  gets setup instructions and exit 2. `install-meta.json` declares the range of
  state schema versions a revision reads and writes; change it with the state
  format. Its tests need no `uv` and use temporary homes only:
  `for suite in scripts/test_install*.py; do python3 "$suite" || break; done`.

[ADR 0005](docs/adr/0005-install-pinned-immutable-versions.md) records why
installations use sealed versions instead of the submodule checkout.

## Validating

Run after any change to an agent, skill, or index document:

```sh
scripts/validate-config.py        # every check and what it covered; exit 1 on a problem
scripts/validate-config.py -q     # only failures and the summary
```

It covers reference integrity (agent → skill, skill → agent, skill → reference
file), index accuracy in both directions, explicit-only parity between Claude and
Codex, frontmatter validity and known keys, tool
names, color uniqueness, bare injection lines, declared chain targets,
that every platform skill directory is a live symlink into `skills/`, and that no doc
outside `evals/` draws a file tree. It runs
under `uv`, its one prerequisite, which supplies PyYAML from the script's inline
metadata. CI runs it on every push, and `.githooks/pre-commit` runs it before any
commit touching `skills/`, `platforms/`, or `scripts/` once `core.hooksPath` points
at `.githooks`. The dotfiles `make install` sets that for its submodule; in a
standalone clone, run `git config core.hooksPath .githooks` once.

For the schemas and file layout of skills and agents, use the
`skill-builder` skill — it is the source of truth for frontmatter keys and
conventions.

### The model's own audit

`scripts/doctor-audit.sh` asks Claude Code to judge the suite: `claude plugin
validate --strict` on `skills/` and the Claude agents, then
`/doctor prompt-audit`, the harness's check for instructions that are outdated,
conflicting, or redundant for the current model. The audit takes no path. It
reads `~/.claude`, so it sees the installed suite rather than a worktree, and
it starts in an empty directory so no project config joins in. It runs read-only
in plan mode, re-enables the bundled skills the suite's settings turn off, makes
model calls, and takes a few minutes, so it stays out of CI. `/skill-review` runs
it every time.

### Evals

The validator checks structure. It cannot tell whether a request still loads the
right skill, or whether `/debugger` still reproduces a bug before editing. The evals
check that behavior. Routing cases send a prompt and check which skill or agent
loads. Behavior cases run a workflow skill or a prompt against a fixture repo and assert on its tool
calls, final text, and the files it leaves.

Run the evals from the suite root. The dry run lists the selected harnesses,
cases, exclusions, estimated CLI runs, and missing prerequisites.

```sh
scripts/run-evals.py --base origin/main --dry-run
scripts/run-evals.py --base origin/main --out /tmp/eval-report.md
scripts/run-evals.py --harness all --base origin/main
scripts/run-evals.py --harness codex --only 'behavior/*' --runs 1
```

By default, changes to shared skills, cases, fixtures, or eval infrastructure
select both harnesses. A platform or adapter change selects its harness.
The runner checks skill links on both revisions and includes local edits.
Documentation alone, Antigravity-only changes, `skills/synced/`, and
`platforms/claude/settings.json.example` require no runs.

Use `--harness claude`, `codex`, or `all` to override selection. Set
`--claude-model`, `--codex-model`, and `--codex-effort` to pin settings.
`--model` works for a single harness. The default `--jobs 4` limits concurrency
across both. Each invocation uses an isolated configuration for its revision.
The working tree supplies the cases for both sides.

Claude runs and shell assertions on either harness require Linux with working
user namespaces and Bubblewrap at `/usr/bin/bwrap`. Preflight checks isolation
and stops if it fails. Use the standalone Claude executable on PATH. Its sandbox
mounts system tools and the selected suite inputs read-only. Only the fixture
persists writes, with `.git` protected unless the profile is `git-write`.
Claude and its subprocesses share host networking for API access and may see
the selected Claude credential. Use trusted cases, fixtures and revisions.
Shell assertions run separately with a read-only fixture, a fresh home, no
host network and no inherited credentials.

Claude Code requires `CLAUDE_CODE_OAUTH_TOKEN` (from `claude setup-token`) or
`ANTHROPIC_API_KEY`. Codex uses your ChatGPT subscription by default.
Run `codex login` and select ChatGPT. The runner links only the file-backed
login from `CODEX_HOME` (default `~/.codex`) into each temporary Codex home.
A keyring-only login cannot be used. Run trusted cases only.
API billing requires both `--codex-auth api-key` and `CODEX_API_KEY`.
A missing subscription login never triggers an API fallback.
For key or token authentication, export the variables or
fill in a local copy of `.env.example` named `.env`. The runner reads the file
itself. Environment values win. From a worktree, pass `--env-file` with the
main checkout's path. Keep credentials out of reports and recordings.

Paste the full report including its closing marker into the PR body. CI checks
the version 2 marker for every affected harness without calling models.
A targeted `--only` report is partial. When a change has no behavioral effect,
give the reason on one line with `evals: n/a — <reason>`.

Each case runs `--runs` times per side (default 3), and a side passes at two thirds
of its counted runs. Runs that end in an error, such as a rate limit, are not
counted; timeouts count as failures.

| Status | Meaning |
|---|---|
| PASS | Both sides pass |
| FAIL | Both sides fail, so the failure predates this change |
| REGRESSION | Base passes, head fails; the runner exits 1 |
| FIXED | Base fails, head passes |
| UNSTABLE | A flagged case whose sides still disagree after confirmation, by a gap noise can produce; not evidence of a change |
| INCONCLUSIVE | A side has fewer than 2 counted runs; re-run the case |
| UNSUPPORTED | The harness cannot provide the required evidence or permissions |
| N/A | The case deliberately excludes the harness |

The runner scores each harness independently. Head comparisons highlight
shared gaps and differences. They do not affect the exit code. A confirmed
regression exits 1. Setup errors and unexpected coverage loss exit 2 and
take precedence. Known exclusions contribute no runs.

Three runs are coarse, so the runner confirms what they flag: a case scored
REGRESSION or FIXED runs 10 more times per side and is rescored on all its runs.
It keeps the flag only if the sides still disagree and Fisher's exact test puts
the gap below p = 0.01, as 13/13 vs 6/13 does and 12/13 vs 8/13 does not.
Identical sides clear that bar about 0.2% of the time at worst. A drop smaller
than about half the runs can go unconfirmed, so re-run an UNSTABLE case that
matters with more `--runs`, and reword a routing prompt that keeps coming back
UNSTABLE. The report shows the combined rates, the p-value, and whether
confirmation held, and the exit code follows the rescored status. Only flagged
cases pay for the extra runs. For any other close call, re-run that case with
`--only <id> --runs 10`. `--runs 1` is a smoke check only: every case comes out
INCONCLUSIVE.

A Claude plugin warning means a plugin loaded alongside the suite and may have
competed for routes. The config turns off the CLI's builtin plugins by name, so a
Claude Code upgrade that ships a new one brings the warning back: add it to
`BUILTIN_PLUGINS` in `scripts/eval_claude.py`.

To triage Claude failures, add `--findings evals/triage/findings.json` to a run. The
runner writes the runs of every case that is neither PASS nor FIXED, on both
sides, to that file. It creates the directory if needed. Run
`/eval-triage evals/triage/findings.json` yourself; it writes a brief to
`evals/triage/<date>-brief.md`. The brief has one section per suite target to
change, and a separate section of eval-case edits that you apply by hand. Apply a
suite section with `/skill-builder apply section N of <brief>`, one at a time, then
prove it with the `--only` command the section names. `evals/triage/` is gitignored.

For each case ID, record both harnesses in `evals/coverage.yaml`. Use
`portable` for shared expectations, `adapted` for different prompts or checks,
and `harness-specific` for a single applicable harness. Give a reason under
`n/a` for exclusions and `unsupported` for missing capabilities. The runner
checks the inventory against the effective cases before making model calls.

Both case types accept `harnesses` (default both), `permissions` (default
`read-only`, also `workspace-write` or `git-write`), and `overrides` keyed
by harness. Overrides can replace prompts or narrow permissions. Behavior
overrides can add assertions and narrow Claude tool grants. The runner
translates known workflow tokens between platforms unless a prompt override
supplies the exact wording.

To add a routing case, add an entry to `evals/routing.yaml`: `expect: <name>`,
`any_of: [..]` when several targets are honestly correct, or `expect: none` for a
prompt that should load nothing. A routing run starts in an empty directory;
`fixture: <path under evals/>` names a directory with `before/` and an optional
`after/`, set up like a behavior fixture with `after/` left unstaged, for a request
that needs a repo to act on. A prompt that fails on base guards nothing. Reword it,
or keep it as a known gap when real users ask that way: mark it `# known gap` and
add a work-shaped entry for the same target beside it. Known gaps read FAIL on both
sides, so the FAIL rows are the skill-improvement backlog, and a change that closes
one shows FIXED.

A behavior case is a directory `evals/behavior/<case>/` holding `case.yaml` and an
optional `fixture/` with `before/` (committed) and `after/` (left uncommitted, or
staged with `stage: true`). `case.yaml` takes `prompt`, `allowed_tools`, `timeout`
(seconds), `stage`, `fixture`, and `assert` alongside the shared fields. No fixture may hold a
symlink, since scratch copies follow them. `fixture: <path under evals/>` shares a
fixture such as `fixtures/ttl-cache` the way a routing entry does, in place of a
`fixture/` directory; a case with both is a setup error. The assertions are `order`, `action_called`, `action_not_called`,
`tool_not_called`, `final_text`, `shell`, `no_paths`, and `prose`; the eval spec in
`docs/specs/` defines their shapes, and the existing cases show each in use.
`prose` scores text with `scripts/prose_score.py` and fails on any metric over its
limit, quoting the text that tripped it: `prose: {source: final_text}` scores the
final text, `prose: {source: {shell: <command>}}` a command's stdout in scratch, and
`limits: {<metric>: <number>}` overrides a default limit for that case.
Use `action_called` with one `action[:regex]` matcher or `action_not_called`
with a list. Match `skill_load`, `agent_start`, `file_read`, `file_edit`, `shell`,
or `final_response`. In `order`, use two action matchers to require the first
action before any matching second action. Edits in one patch cannot prove
strict ordering. See the [multi-harness spec](docs/specs/2026-12-30-multi-harness-evals.md).

For Claude native tool checks, `order` takes `first` and `before`, each `<tool[:regex]>`, so `before: Edit:/cache\.py`
counts only edits to that file; for any tool but Bash the regex runs against the
call's input JSON.

Write prompts the way a user would ask: concrete, specific, often terse. Never
paraphrase the target's description. A prompt that echoes the description passes
without showing that real requests reach the target.

`scripts/test_evals.py` tests the CLI, the adapters' recordings in `evals/recordings/`,
the report check, and integration across modules; each extracted module has its own
`scripts/test_eval_<area>.py`. None makes model calls, and all run in CI. Run all offline eval
tests with `for suite in scripts/test_eval*.py; do uv run "$suite" || break; done`.
Its `Characterize*` tests compare the runner's verdicts, scoring, reports and
findings with the goldens in `evals/characterization/`, frozen from the runner
before its refactor; that directory's README names the revision and says when
a golden may change.

`scripts/test_prose_score.py` tests the scorer one metric at a time and checks its
calibration: every human sample in `evals/prose/samples/` must pass and every slop
sample must fail. It also runs in CI; after changing a limit or
`evals/prose/wordlists.yaml`, run it to confirm the samples still sort.

## Conventions

- Conventional Commits, scoped by area: `feat(skills):`, `fix(agents):`,
  `docs(codex):`, `build(scripts):`.
- Keep commit messages and PR descriptions short — a subject line and a few lines of
  why. Never attach a TODO list or suggested follow-up work.
- Never append tool or session attribution to commits or PR descriptions. A human
  contributor's `Co-authored-by` trailer is credit, not attribution, and stays.
- Never read or commit secret-bearing files (`.env`, keys, credentials).
- Write US English everywhere: `behavior`, `color`, `optimize`, `canceled`. CI runs
  `uvx typos@1.52.0` on every push and fails on British spellings. Run it before
  committing. `_typos.toml` holds the locale, the exclusions, and the British forms
  the dictionary misses; add a word there when the check lets one through.
