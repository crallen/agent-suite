---
name: research
description: Research a question against primary sources in the background and save cited findings as Markdown
argument-hint: [question to research]
disable-model-invocation: true
---

Launch a background subagent with a fresh context to research the question in the request, and keep working while it reads; where the harness has no background subagent, do the research yourself. Brief it to:

1. Investigate against primary sources: official docs, source code, specs, first-party APIs. Follow every claim back to the source that owns it; a secondary write-up is a lead, not a source.
2. Write the findings to one Markdown file, each claim cited, with anything it could not confirm marked as unconfirmed.
3. Save the file where this repo already keeps such notes (check for `docs/research`, `docs/notes`, `research`, or `notes`), or under `docs/research/` when there is no convention, and report the path.
