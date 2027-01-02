---
name: frontend-audit
description: Audit a frontend surface's states, accessibility, responsiveness, and anti-patterns without editing files
argument-hint: [surface to audit]
agent: frontend-engineer
context: fork
disable-model-invocation: true
---

Report only; do not edit repository files.

Audit the frontend surface the request names: screen intent, hierarchy, states, accessibility, responsiveness, and anti-patterns. Prefer `frontend-patterns/reference/anti-patterns.md`. When a dev server or URL is available and the host provides a browser tool, open the surface to inspect live states, desktop and mobile viewports, and light/dark appearance before reporting; otherwise audit from the code and note what still needs browser confirmation. If implementation is needed afterward, recommend the `frontend` workflow.

Report in this format:

```markdown
## Summary

## Findings
| Area | Issue | Impact | Better direction |
|---|---|---|---|

## Validation Gaps

## Recommendations
```
