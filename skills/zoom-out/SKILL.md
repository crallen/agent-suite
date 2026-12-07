---
name: zoom-out
description: Map the modules and callers around an unfamiliar area of code, in the project's domain vocabulary
argument-hint: [area or module]
disable-model-invocation: true
---

I don't know this area of code well. Go up a layer of abstraction.

Start by listing the repository files (`git ls-files | head -200`, or `ls` outside a git repository). Read `CONTEXT.md` (or `CONTEXT-MAP.md`) at the repo root if present, then give me a map of all the relevant modules and callers of the area named in the request, in its domain vocabulary.
