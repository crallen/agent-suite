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
| `evals/` | Routing cases, behavior cases with their fixture repos, the CLI recordings the eval tests parse, and the prose samples that calibrate the scorer |
| `scripts/` | The validator, the eval runner and its tests, the prose scorer and its tests, the eval-report check, and the doctor audit |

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
`eval-triage` is shared with no platform: it drives this repo's Claude-only eval
runner.
`wayfinder-loop` is the one skill that names a host's tools in its body: it runs
only inside T3 Code, which hosts both Claude Code and Codex, so it is linked for
Codex and not Antigravity.

## Index documents

Each platform has one, and each describes only what that harness actually has.
Do not port machinery across: an index that explains an agent roster to a harness
with no agent roster spends context on an absence and invites the model to reach
for something that is not there.

Codex's is the only index with a skills table, since Claude Code and Antigravity
inject the listing from frontmatter themselves.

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
under `uv`, the one prerequisite, which supplies PyYAML from the script's inline
metadata. CI runs it on every push, and `.githooks/pre-commit` runs it before any
commit touching `skills/`, `platforms/`, or `scripts/` once `core.hooksPath` points
at `.githooks` (the dotfiles `make install` sets that).

For the schemas and file layout of skills and agents, use the
`skill-builder` skill — it is the source of truth for frontmatter keys and
conventions.

### The model's own audit

`scripts/doctor-audit.sh` asks Claude Code to judge the suite: `claude plugin
validate --strict` on `skills/` and the Claude agents, then
`/doctor prompt-audit`, the harness's check for instructions that are outdated,
conflicting, or redundant for the current model. The audit takes no path. It
reads `~/.claude`, so it sees the installed checkout rather than a worktree, and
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

Run them on any PR that touches `skills/` or `platforms/`, and paste the report into
the PR body:

```sh
scripts/run-evals.py --base main            # every case, 3 runs per side
scripts/run-evals.py --only 'behavior/*'    # case ids matching a glob
```

The runner builds one Claude Code config from `--base` and one from the working
tree, uncommitted edits included, and runs every case against both. A PR that
changes no behavior carries `evals: n/a — <reason>` instead. CI's `eval-report`
workflow makes no model calls: it fails a PR whose body has neither the report's
closing marker nor that line. Changes only to `skills/synced/` or
`platforms/claude/settings.json.example` do not trigger it.

The runner needs `CLAUDE_CODE_OAUTH_TOKEN` or `ANTHROPIC_API_KEY`. Create a token
with `claude setup-token`, then export it or copy `.env.example` to `.env` and fill
it in. A variable already in the environment wins over the file. The runner reads
`.env` itself and passes the token only to the `claude` processes it starts, so an
agent running the evals never sees it. A worktree has no `.env` of its own; pass
`--env-file` with the main checkout's.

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

An isolation warning means a plugin loaded alongside the suite and may have
competed for routes. The config turns off the CLI's builtin plugins by name, so a
Claude Code upgrade that ships a new one brings the warning back: add it to
`BUILTIN_PLUGINS` in the runner.

To triage failures, add `--findings evals/triage/findings.json` to a run. The
runner writes the runs of every case that is neither PASS nor FIXED, on both
sides, to that file. It creates the directory if needed. Run
`/eval-triage evals/triage/findings.json` yourself; it writes a brief to
`evals/triage/<date>-brief.md`. The brief has one section per suite target to
change, and a separate section of eval-case edits that you apply by hand. Apply a
suite section with `/skill-builder apply section N of <brief>`, one at a time, then
prove it with the `--only` command the section names. `evals/triage/` is gitignored.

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
(seconds), `stage`, `fixture`, and `assert`, and no other keys; no fixture may hold a
symlink, since scratch copies follow them. `fixture: <path under evals/>` shares a
fixture such as `fixtures/ttl-cache` the way a routing entry does, in place of a
`fixture/` directory; a case with both is a setup error. The assertions are `order`,
`tool_not_called`, `final_text`, `shell`, `no_paths`, and `prose`; the eval spec in
`docs/specs/` defines their shapes, and the existing cases show each in use.
`prose` scores text with `scripts/prose_score.py` and fails on any metric over its
limit, quoting the text that tripped it: `prose: {source: final_text}` scores the
final text, `prose: {source: {shell: <command>}}` a command's stdout in scratch, and
`limits: {<metric>: <number>}` overrides a default limit for that case.
`order` takes `first` and `before`, each `<tool[:regex]>`, so `before: Edit:/cache\.py`
counts only edits to that file; for any tool but Bash the regex runs against the
call's input JSON.

Write prompts the way a user would ask: concrete, specific, often terse. Never
paraphrase the target's description. A prompt that echoes the description passes
without showing that real requests reach the target.

`scripts/test_evals.py` tests the runner's stream parser, assertions, and scoring,
plus the report check, against `evals/recordings/`. It makes no model calls and runs
in CI; run it after changing either eval script.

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
