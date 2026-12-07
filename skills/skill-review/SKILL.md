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

1. List the existing agents and skills first, from the harness's agent and skill
   directories.
2. Run `scripts/validate-config.py -q` from the suite root, the repository whose
   `skills/` directory the harness's skills link into, and report its failures
   first.
3. Where the `claude` CLI is installed, run `scripts/doctor-audit.sh` from the same
   root; it makes model calls and takes several minutes.
4. Review the artifacts the request names, or the whole suite when it names none:
   structure, cross-references, permission models, explicit-only invocation, and
   content quality.
5. Report real issues with consequence, most severe first, each with its file and
   line, impact, and fix.
