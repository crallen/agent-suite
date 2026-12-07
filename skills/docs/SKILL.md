---
name: docs
description: Generate or update project documentation, checked against the source
argument-hint: [doc type or target (optional)]
context: fork
disable-model-invocation: true
---

Load the `doc-templates` skill, then generate or update documentation for this project. Read the source code and existing documentation to ensure accuracy.

If the request names no documentation type, assess what documentation exists and what's missing, then create the most impactful additions and list the rest as suggestions in your report.

If you are running without the conversation history, work from the request alone; if it leans on context that is not here, stop and report what is missing rather than guessing.
