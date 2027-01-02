---
name: frontend-critique
description: Critique a frontend surface's UX and visual direction, then suggest targeted improvements
argument-hint: [surface to critique]
agent: frontend-engineer
context: fork
disable-model-invocation: true
---

Report only; do not edit repository files.

Critique the frontend surface the request names: task clarity, hierarchy, interaction tone, copy quality, and whether the UI feels product-specific rather than generic. Prefer `frontend-patterns/reference/anti-patterns.md`, plus any accessibility or architecture reference that materially affects the critique. When a dev server or URL is available and the host provides a browser tool, open the surface to judge live hierarchy, spacing, and responsiveness before writing the critique; otherwise critique from the code and note what needs visual confirmation. If implementation is needed afterward, recommend the `frontend` workflow.

Report in this format:

```markdown
## Summary

## What Works

## Must-Fix
| Area | Issue | Why it matters | Suggested improvement |
|---|---|---|---|

## Optional Polish
| Area | Opportunity | Suggested improvement |
|---|---|---|
```
