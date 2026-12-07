---
name: test
description: Run the project's tests, analyze failures and coverage, and suggest fixes
argument-hint: [scope (optional)]
context: fork
disable-model-invocation: true
---

Load the `test-strategy` and `coding-guardrails` skills, then run the project's test suite, within the scope the request names if any, and analyze the results. If tests fail, investigate the failures and suggest fixes. If coverage data is available, identify areas with low coverage.

If you are running without the conversation history, work from the request alone; if it leans on context that is not here, stop and report what is missing rather than guessing.
