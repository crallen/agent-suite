---
name: skill-review
description: Review the suite's skills and agents for correctness, consistency, permissions, and convention fit.
argument-hint: [artifacts to focus on (optional)]
disable-model-invocation: true
context: fork
agent: skill-reviewer
---

# Skill Review

Review the suite's skills and agents against the `skill-builder` conventions and
the `skill-design` principles, loading either one not already loaded. Read-only;
edit nothing.

1. Find the suite checkout: the working directory's Git root
   (`git rev-parse --show-toplevel`), accepted only when it holds `skills/`,
   `platforms/claude/` and `scripts/validate-config.py`. When it is not, fall
   back to the development override of the harness running the review
   (`claude`, `codex` or `antigravity`): the link
   `${XDG_DATA_HOME:-$HOME/.local/share}/agent-suite/active/<harness>`, used
   only when it resolves to a directory outside that `agent-suite/versions/`
   and that directory's Git root passes the same test. Otherwise stop before
   running anything and report that the review needs a suite checkout: run it
   from inside a clone of agent-suite, or enable a development override.
2. List the existing agents and skills from that checkout.
3. Run `scripts/validate-config.py -q` from the checkout root and report its
   failures first.
4. Where the `claude` CLI is installed, run `scripts/doctor-audit.sh` from the same
   root; it makes model calls and takes several minutes.
5. Review the artifacts the request names, or the whole suite when it names none:
   structure, cross-references, permission models, explicit-only invocation, and
   content quality.
6. Report real issues with consequence, most severe first, each with its file and
   line, impact, and fix.
