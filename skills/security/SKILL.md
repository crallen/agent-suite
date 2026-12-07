---
name: security
description: Run a security assessment on code, configuration, and dependencies
argument-hint: [scope, or a base ref like main (optional)]
agent: security-analyst
context: fork
disable-model-invocation: true
---

Perform a security assessment. This is read-only; edit nothing. Follow the `security-analysis` skill; when it is not already loaded, read its SKILL.md, whose directory sits beside the `code-review-checklist` skill's.

Start by picking the target: run `sh <dir>/scripts/review-diff.sh --select <arguments>` from the project root, where `<dir>` is the `code-review-checklist` skill's directory (the one holding its SKILL.md), passing the arguments given with this invocation verbatim, or none when there are none. Act on what it prints:

- **A diff**: assess the changed code for vulnerabilities, then broaden to project-wide concerns (secrets in config, dependency manifests, attack surface) as relevant. Apply a leading `Focus:` line, and repeat a leading `Note:` line in the report.
- **`(focus: …)`**: focus the analysis on the named files or directories.
- **`(no pending changes)` or `(not a git repository)`**: assess the full codebase.
- **`REVIEW BLOCKED`, or any other line in parentheses**: relay it and stop.
