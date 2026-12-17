# Seating Reviewers on Several Providers

Shared by `council` and `council-review`.

## Who sits

Three reviewers, one flagship model from each of three providers, at high reasoning
effort. Models named in the request win, then any council the user's or project's
instructions name, then each provider CLI's default model. When fewer than three
providers are reachable, fill the empty seats with fresh-context reviewers on a
provider already seated, or on the session's own model through the harness's
subagents when none is, and say in the report which seats fell back.

## Reaching each provider

Use the harness's own delegation tool first when it can target the provider; it
tracks the run and returns the reply. Otherwise run the provider's CLI headless, in
its read-only mode, from the repository root, with the review brief as the prompt.
Run each seat as a background command so the three proceed in parallel, and capture
each reply to a file in the system temp directory.

| Provider | Headless, read-only invocation |
|---|---|
| OpenAI (Codex CLI) | `codex exec -s read-only -C <repo> -m <model> -c model_reasoning_effort=high "<brief>"` |
| Anthropic (Claude Code CLI) | `claude -p --permission-mode plan --output-format json --add-dir <dir> --model <model> "<brief>"`; the reply is the JSON's `result`, the model ran is in `modelUsage` |
| Google (Gemini CLI) | its non-interactive prompt flag, an approval mode that refuses edits, and its include-directories flag; confirm all three in `gemini --help` before the first run, since the flags have changed between releases |

A brief that names files outside the repository, such as a rubric's SKILL.md,
needs their directory readable by the reviewer: `<dir>` above, and the Gemini
include flag. Codex's read-only sandbox already reads outside the workspace.

Before seating a provider, confirm its CLI is on `PATH` and signed in with a
one-line prompt. A missing or signed-out CLI is an empty seat to fill by the
fallback rule, not a reason to stop.

Report the model the CLI says it ran, not the one you asked for. Where a CLI
reports none, give the requested model and mark it unconfirmed.
