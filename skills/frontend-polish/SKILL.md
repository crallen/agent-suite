---
name: frontend-polish
description: Apply a focused frontend polish pass before handoff, with verification and restraint
argument-hint: [surface to polish]
disable-model-invocation: true
---

Run a focused polish pass on the surface the request names: clarity, states, responsiveness, accessibility, and visual discipline, without expanding into unrelated redesign. Delegate the pass to a frontend-capable subagent where the harness has one; otherwise load `frontend-patterns` and `coding-guardrails` and do it directly. When a dev server or URL is available and the host provides a browser tool, verify the polished surface across desktop and mobile viewports and light/dark appearance; otherwise report what still needs browser confirmation.
