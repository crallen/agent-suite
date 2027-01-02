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

There are two ways to install the suite. A standalone installation, described
below, needs only this repository. The `dotfiles` repository still consumes the
suite as a Git submodule and links it into each harness with GNU Stow; machines set
up that way keep working as before, and nothing here is stowed directly. Use one
method per machine. On its own the standalone installer reports links that
`dotfiles` created as conflicts and changes nothing. Given the checkout with
`--dotfiles-root <path>`, it adopts the links it can prove `dotfiles` created, moves
Claude settings kept in the Claude package into a private local file with a backup
under `~/.local/state/agent-suite/backups/`, and stops with manual steps when a
harness directory is folded into the package or Claude wrote its own entries into the
old skills or agents directory. When `~/.claude/settings.json` is absent and the
package copy lacks the suite's required deny rules or hooks, it stops and names them
instead of installing a less protected file. It also stops when the package copy is
a hard link or belongs to another user, since moving it would carry another file's
contents along. `--dry-run` previews the adoption.

### Prerequisites

- Linux or macOS. No elevated privileges are needed.
- Git.
- Python 3.12 or newer as `python3`. An older interpreter gets setup instructions
  and exit code 2.

The installer uses the Python standard library only. It needs neither Stow, Make
nor `uv`, and none of the harness CLIs have to be installed.

### Install

```sh
git clone https://github.com/crallen/agent-suite.git
cd agent-suite
python3 scripts/install.py install
```

This installs the checkout's committed `HEAD` for Claude Code, Codex and
Antigravity on a machine without an installation; later runs keep to the harnesses
already installed. Uncommitted changes are never installed. Add `--harness claude`,
`--harness codex` or `--harness antigravity`, repeatable, to choose harnesses,
`--revision <commit, branch or tag>` to install another commit of the checkout, and
`--dry-run` to see the plan without changing anything.

The installer exports the runtime files of that commit (skills, platform views,
and the installer itself) into `~/.local/share/agent-suite/versions/<sha>`,
verifies them against Git's object IDs and makes them read-only. It then links
each harness to that version and puts a launcher at `~/.local/bin/agent-suite`.
After that the clone is no longer needed; the launcher runs the installed copy.
Add `~/.local/bin` to `PATH`, or call the launcher by its full path.

`XDG_DATA_HOME` and `XDG_STATE_HOME` move the version store and the state directory
when set to absolute paths.

### What the installer owns

| Harness | Entries the installer manages |
|---|---|
| Claude Code | `~/.claude/CLAUDE.md`, one link per suite agent in `~/.claude/agents` and per skill in `~/.claude/skills`, and `~/.claude/settings.json` when none exists yet |
| Codex | `~/.codex/AGENTS.md` and one link per Codex skill in `~/.codex/skills` |
| Antigravity | `AGENTS.md`, `skills`, `hooks` and `hooks.json` in `~/.gemini/config` |

The skill and agent directories themselves stay real directories, so personal
skills, Codex's `.system` skills, Claude's own `synced/` and `.trash/` entries,
and any other file beside the suite's links are left alone. The installer records
every link it created in an ownership manifest under
`~/.local/state/agent-suite` and removes only links it can verify as its own.
A real file, or a link it did not create, at a path the suite needs is a
conflict: the installer lists every conflict, writes nothing to the harness
directories, and exits 1. Move the file aside and run the command again.

### Check, status and repair

```sh
agent-suite status       # each harness's mode, revision and health, and any pending recovery
agent-suite check        # verify every managed entry; exit 1 on any drift
agent-suite repair       # restore missing or wrong suite links from the installed version
agent-suite recover      # finish an interrupted transaction
```

`status` and `check` write nothing and need no network. Each command accepts
`--harness` to narrow it and `--json` for machine-readable output; `repair`
also accepts `--dry-run`. To install a newer commit, pull in your clone and run
`python3 scripts/install.py install` again; a healthy installation of the same
commit is left unchanged.

| Exit code | Meaning |
|---|---|
| 0 | Success, or a healthy installation |
| 1 | Drift, a validation failure or an ownership conflict |
| 2 | Invalid arguments or configuration, or a missing prerequisite |
| 3 | The operation failed and the previous state was restored |
| 4 | Recovery needs manual intervention |

### Versions and development overrides

```sh
agent-suite update --lock-file agent-suite.lock   # install the upstream default branch and pin it
agent-suite rollback                              # return to the previous stable version, offline
agent-suite rollback --revision <sha>             # or to a specific retained version
agent-suite versions                              # installed versions and what keeps each one
agent-suite prune                                 # remove versions nothing needs any more
agent-suite dev enable codex --source "$PWD"      # run one harness from a suite checkout
agent-suite dev status                            # each harness's mode, source and health
agent-suite dev disable codex                     # back to the stable version
```

`update` fetches the upstream default branch once, verifies the candidate, and
lets that candidate's own installer make the change; the launcher switches to the
new installer only after it succeeded. `--dry-run` previews the plan without
running any new code. With `--lock-file`, `update` and `rollback` rewrite the pin
only after the new version verifies, inside the same transaction, and never stage
or commit it. `install --lock-file <path>` installs exactly the pinned version and
never moves the pin. The installer keeps the current version and the two before it;
`prune --dry-run` shows what else would go, and `prune --lock-file <path>` also keeps
the version the pin names. A development override changes only
the named harness and never the pin; `agent-suite repair --harness <name>`
picks up skills added to or removed from the checkout. `status` and `dev status`
accept `--lock-file` to report pin drift. Besides `update`, only `--upstream` on
`status` or `versions`, installing a version that is not retained, and moving the
pin with `rollback --lock-file`, which first checks the version is still on the
default branch, reach the network. Offline, `rollback --lock-file` pins only a
version recorded as coming from upstream, and says it skipped that check.

### Recovery

Every change runs as a transaction. The installer takes a lock, writes a journal to
`~/.local/state/agent-suite/journal.json` before touching anything, and names in
it the installed version doing the work. If a step fails, it restores the previous
links and exits 3. If the process is interrupted, `status` and `check` report the
unfinished transaction, and `agent-suite recover`, or the next `install` or
`repair`, finishes it before doing anything else, handing it to the version that
wrote the journal when that is not the one running. If that version is missing
or has changed since, nothing is touched and the command exits 4. When recovery
finds a path changed by something other than the installer, it leaves that path
alone, keeps the journal, names the affected paths and exits 4; resolve those
paths by hand, then run `agent-suite repair`. An interrupted `update` or
`rollback` that had already rewritten the pin is recovered only when you name
the pin file again, as in `agent-suite recover --lock-file agent-suite.lock`;
the journal alone never decides which file outside the installer's storage to
restore.

Before running, an installed version checks that its files still match the digest
recorded when it was installed, and recovery runs only a journal writer the manifest
records with that same digest; anything else exits 4 without running it. State
written by an earlier installer is upgraded to the current format the first time a
newer one changes anything; from then on the earlier installer refuses it.

If the launcher is missing or broken, run `python3 scripts/install.py install` from
a clone again.

### Removal

```sh
agent-suite uninstall --harness codex
```

This removes the suite's verified links for the named harnesses (repeat `--harness`
for several) and keeps personal content, including `~/.claude/settings.json`. It
leaves the launcher and installed versions in place. After every harness is
uninstalled, remove those too; the version directories are read-only, so make them
writable first:

```sh
chmod -R u+w ~/.local/share/agent-suite
rm -rf ~/.local/share/agent-suite ~/.local/state/agent-suite ~/.local/bin/agent-suite
```

### Developer hooks

A clone runs the suite's validator before each commit touching `skills/`,
`platforms/` or `scripts/` once Git uses its hooks directory. `dotfiles` sets this
for its submodule; in a standalone clone, set it yourself:

```sh
git config core.hooksPath .githooks
```

The hook runs `scripts/validate-config.py`, which needs
[`uv`](https://docs.astral.sh/uv/). Any hook already installed in the clone's
`.git/hooks/pre-commit` still runs first.

### Claude Code settings

`platforms/claude/settings.json.example` is the starting point for
`~/.claude/settings.json` — the deny list that keeps agents out of `.env` files and
private keys, a hook that flags file trees written into Markdown, the plugin set,
and the runtime preferences.

The live file is **not** tracked. It is machine-local on purpose: which plugins and
marketplaces a machine enables is a property of that machine, and a work laptop
should be able to register a private marketplace without that path landing in a
public repo. `dotfiles` gitignores it.

The standalone installer seeds `~/.claude/settings.json` from the example when the
file does not exist, and never changes an existing one. When an existing file lacks
the suite's required rules, `install` and `repair` print what is missing and still
succeed, and `check` exits 1.

On a `dotfiles` machine, `make install` seeds it instead, copying the example into
the Stow package when no settings file is there yet:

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
