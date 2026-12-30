# agent-suite

Software engineering agents and skills, shared across Claude Code,
Codex, and Antigravity.

Extracted from the `dotfiles` repo — it was `claude/.claude/` and the agent-suite
half of `opencode/.config/opencode/`, with its history intact.

## Repo Layout

`skills/` is the canonical tree. `platforms/` holds each harness's view of it: an
index document written for that harness, its own agents where it has
them, and skill directories symlinked back into `skills/`. Claude Code consumes
`skills/` whole, so its view has no skill directory.

`evals/` holds the routing and behavior eval cases, and `scripts/` the validator and
eval runner described below. [AGENTS.md](AGENTS.md) covers how to work on the repo.

## Working here

`skills/<name>/` is the single source of truth for every shared skill, and each
platform's copy is a **symlink** to it — so there is nothing to sync and drift is
impossible. Every skill carries a `name:` matching its directory, which is what lets
one file serve all three harnesses: Claude Code treats it as a display name, and
Codex and Antigravity fall back to the directory name.

Editing `skills/<name>/SKILL.md` changes it everywhere at once.

`scripts/validate-config.py` is the broader check — reference integrity (agent → skill,
skill → agent, skill → reference file), index accuracy across the three index documents, frontmatter validity, and shared-skill link integrity. It runs
in CI via `.github/workflows/validate.yml`. Run it after any change to an agent, skill,
or any of the three index documents:

```sh
scripts/validate-config.py        # list every check and what it covered; exit 1 on any problem
scripts/validate-config.py -q     # only failures and the summary, for a git hook
```

### Evaluating changes

Use [the eval runner](scripts/run-evals.py) to compare the base revision with your
working tree. Install the affected CLIs and set `CLAUDE_CODE_OAUTH_TOKEN` or
`ANTHROPIC_API_KEY` for Claude Code. Codex uses your ChatGPT subscription
through a file-backed `codex login` by default. To use API billing explicitly,
set `CODEX_API_KEY` and pass `--codex-auth api-key`.
The runner can also load these from the file named by `--env-file`.

```sh
scripts/run-evals.py --base origin/main --dry-run
scripts/run-evals.py --base origin/main --out /tmp/eval-report.md
```

Check the planned run count first. Live runs may incur charges. The runner
selects the affected harnesses, scores each independently, and compares their
head results when both run. Paste the full report into the PR body.
For a change with no behavioral effect, give a reason with `evals: n/a — <reason>`.
See [Evals](AGENTS.md#evals) for case definitions, coverage limits, and scoring.

For a separate audit of the installed Claude instructions, use the doctor audit.
`scripts/doctor-audit.sh` asks Claude Code itself: `claude plugin validate --strict`
on the Claude trees, then `/doctor prompt-audit` against the installed suite. It makes
model calls, takes a few minutes, and runs as part of every `/skill-review`.

Sharing is opt-in by existence — a platform gets a skill only if someone creates the symlink.

Skills are the only invocable unit: a workflow skill is invoked by name as `/name`
on Claude Code and Antigravity and `$name` on Codex. See
[ADR 0003](docs/adr/0003-skills-are-the-only-invocable-unit.md).

## Installation

Consumed as a git submodule by the `dotfiles` repo, which symlinks these directories
into the paths each harness expects and applies them with GNU Stow. Nothing here is
stowed directly.

### Claude Code settings

`platforms/claude/settings.json.example` is the starting point for
`~/.claude/settings.json` — the deny list that keeps agents out of `.env` files and
private keys, a hook that flags file trees written into Markdown, the plugin set,
and the runtime preferences.

The live file is **not** tracked. It is machine-local on purpose: which plugins and
marketplaces a machine enables is a property of that machine, and a work laptop
should be able to register a private marketplace without that path landing in a
public repo. `dotfiles` gitignores it.

`dotfiles` seeds it on `make install`, copying the example into the Stow package
when no settings file is there yet:

```sh
cp agent-suite/platforms/claude/settings.json.example claude/.claude/settings.json
```

That guard is there because Stow is silent about the gap — without it a fresh machine
stows cleanly and simply has no `~/.claude/settings.json`, secret-file deny list
included.

Nothing syncs the two afterward. Update the example when a setting is worth carrying
to the next machine, and leave machine-local additions out of it.

## Conventions

- Commits use Conventional Commits, scoped by area (`feat(skills):`, `chore(scripts):`).
- A shared skill is edited only at `skills/<name>/`; sharing it with a new platform adds
  a symlink and an index row, committed together under the `skills` scope.
- Never read or commit secret-bearing files (`.env`, keys, credentials).

## Acknowledgments

The suite draws inspiration from Matt Pocock's
[skills](https://github.com/mattpocock/skills) repo (MIT) — several skills (`skill-design`,
`code-review-checklist`, `domain-modeling`, `retro`, `implement-spec`,
the grill skills, and the wayfinder skills) adapt material from it directly. The PR
body guidance in `git-conventions` reworks ideas from Humanlayer's
[show-me](https://github.com/humanlayer/skills) skill (MIT), by way of that repo.

It also draws on Cursor's [pstack](https://github.com/cursor/plugins/tree/main/pstack)
skills. The `unslop`, `why`, and `blast-radius` skills, the `coding-guardrails` principle
references (type-system discipline, idempotency, build-the-lever, encode-lessons-in-structure),
and the `doc-templates` framework guidance (Diátaxis, Simplified Technical English) are
independent reimplementations of ideas from it — reworked in our own words, since that repo
carries no license.

Theo Browne's [tstack](https://github.com/t3dotgg/tstack) (MIT) is the source of three
skills: `catch-up` folds its `catch-up` and `modernize` into one, `babysit` adapts
`babysit-pr`, and `council` adapts `council` with the review brief from `sol-loop`.
`git-conventions` takes its problem-first PR description and contributor-credit rules
from tstack's `file-pr` and `takeover`.

## License

MIT — see [LICENSE](LICENSE). Third-party attribution is in [NOTICE](NOTICE):
portions of the suite are adapted from
[mattpocock/skills](https://github.com/mattpocock/skills), also MIT.
