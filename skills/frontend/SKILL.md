---
name: frontend
description: Build, update, or fix frontend UI components and pages
argument-hint: [request]
disable-model-invocation: true
---

Implement or modify frontend code for the request, delegating the UI work to a frontend-capable subagent where the harness has one, and otherwise loading `frontend-patterns` and `coding-guardrails` and doing it directly. If the request is under-specified in a way that materially changes the result, ask concise clarifying questions first. If it is really a broader workflow, information-architecture, or design-direction problem, say so and recommend the `spec` workflow.
