# Codex Reference

Discovery, frontmatter, invocation, and index rules for Codex. Codex consumes skills
only; this suite ships it no agents. In this repo `platforms/codex/` holds the index
and the shared skill symlinks.

## Discovery

The installer, or the dotfiles on a machine set up through them, links each skill
in `platforms/codex/skills/` into `~/.codex/skills/<name>`, one link per skill,
beside Codex's bundled `.system` skills and any personal ones. Codex also scans
`$HOME/.agents/skills` and a repo's `.agents/skills`. It does not merge two skills
that share a `name`; both appear in the selector.

An installer link resolves into an installed, read-only version of the suite,
which carries no Git metadata and none of the suite's scripts. A workflow skill
that runs suite scripts or writes into the suite therefore works from a suite
checkout: the working directory's Git root, when it holds `skills/`,
`platforms/claude/` and `scripts/validate-config.py`. Failing that, it falls
back to Codex's development override, the link
`${XDG_DATA_HOME:-$HOME/.local/share}/agent-suite/active/codex`, when it
resolves outside the installer's `versions/` directory to a checkout whose Git
root passes the same test. Anywhere else it stops before running a script or
writing a file.

## Skill Frontmatter

```yaml
---
name: skill-directory-name
description: What the skill covers and when to load it.
---
```

`name` and `description` are required. Claude Code's extra keys
(`disable-model-invocation`, `context`, `agent`, `argument-hint`) are ignored.
Optional directories beside `SKILL.md` include `scripts/`, `references/`,
`assets/`, and `agents/`; this suite uses `reference/` and `agents/`.

## Invocation

The model loads a skill implicitly when its description matches the task. The user
invokes one explicitly as `$name`, optionally followed by arguments
(`$skill-review skill-builder`), or picks it from `/skills`.

## Explicit-Only Skills

A workflow skill turns implicit invocation off in `agents/openai.yaml` beside its
`SKILL.md`:

```yaml
policy:
  allow_implicit_invocation: false
```

The default is `true`. With `false`, Codex never loads the skill from a matching
prompt, and `$name` still works. Every workflow skill linked to Codex carries this
file; a method skill carries none. The same file can hold `interface` (display
metadata for the ChatGPT app) and `dependencies.tools` (MCP servers the skill
needs); this suite sets neither.

Source: <https://developers.openai.com/codex/skills>.

## Index

`platforms/codex/AGENTS.md` carries the only skills table among the indexes: one
row per linked skill, with its description and when to reach for it. The validator
fails a linked skill the index never mentions. A workflow skill's row names its
`$name` invocation.
