---
name: debugger
description: Run a systematic debugging session on a described issue, reproducing it before theorizing
argument-hint: [issue description]
context: fork
disable-model-invocation: true
---

Load the `debugging-methodology` and `coding-guardrails` skills, then investigate the issue described in the request. Build the Phase 0 feedback loop before forming any theory, then follow the remaining phases in order. Report the root cause and the fix or, if the cause stays out of reach, what was ruled out and what remains.

If you are running without the conversation history, work from the issue as described and any paths it names; if it leans on context that is not here, stop and report what is missing rather than guessing.
