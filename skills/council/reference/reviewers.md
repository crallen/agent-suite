# Seating Reviewers on Several Providers

Shared by `council`, `council-review`, and `spec-council`.

## Who sits

Three reviewers, one flagship model from each of three providers, at high reasoning
effort. Models named in the request win, then any council the user's or project's
instructions name, then each provider's newest flagship model. When fewer than three
providers are reachable, fill the empty seats with fresh-context reviewers on a
provider already seated (preferring distinct model families when available), or on the
session's own model through the harness's subagents when none is, and mark each
fallback in the report.

## Reaching each provider

### 1. Host cross-provider delegation (preferred when available)

Use the host's cross-provider delegation tool first when it can target other
providers — it tracks runs, returns replies, and keeps child threads alive for
follow-up rounds.

In T3 Code (`orchestrator_capabilities`, `delegate_task`, `task_status`, `task_cancel`,
`t3_thread_send`, `t3_thread_read`):

1. Call `orchestrator_capabilities` (with `search` for any user-requested model outside
   the short list) and filter `providers` to those with `canRunChildTask: true`.
2. Resolve the **newest** matching model ID from the live catalog rather than
   hardcoding version numbers, checking each model's declared `options` array and
   passing only keys and values it supports:

   | Seat | Preferred `driverKind` | Model match | High-reasoning option |
   |---|---|---|---|
   | GPT Astra | `codex` | newest model matching `astra` | `reasoningEffort: "high"` |
   | Claude Opus | `claudeAgent` | newest model matching `opus` | `effort: "high"` |
   | Gemini Neon | `antigravity` | newest model matching `neon` (skip orchestrator variants) | `thought_level: "high"` |

   If a target model is absent on its preferred provider, check another enabled
   provider hosting that model family before falling back to that provider's flagship.
3. Launch all three seats in parallel in one turn with `delegate_task`: `role: "review"`,
   `mode: "async"` (end the turn to wait for completions; do not poll),
   `isolation: "shared"` (so reviewers see uncommitted edits), and
   `interactionMode: "plan"`. Record each seat's `taskId`, child `threadId`, verbatim
   `link`, and resolved provider and model. If a seat fails or stalls, stop it with
   `task_cancel` and re-seat once on a fallback model.
4. For multi-round councils (round 2+), send each re-seated reviewer a follow-up on its
   **existing child thread** in parallel via `t3_thread_send` (`mode: "auto"`, keeping
   its thread context rather than setting `freshContext: true`) with only what changed
   and what was disputed, then end the turn to wait for completions. Include each child
   thread's verbatim `link` in the final report.

### 2. Headless CLI fallback

When no cross-provider delegation tool is available, run each provider's CLI headless,
in its read-only mode, from the repository root, with the review brief as the prompt.
Run each seat as a background command so the three proceed in parallel, and capture
each reply to a file in the system temp directory.

| Provider | Headless, read-only invocation |
|---|---|
| OpenAI (Codex CLI) | `codex exec -s read-only -C <repo> -m <model> -c model_reasoning_effort=high "<brief>"` |
| Anthropic (Claude Code CLI) | `claude -p --permission-mode plan --output-format json --add-dir <dir> --model <model> "<brief>"`; the reply is the JSON's `result`, the model ran is in `modelUsage` |
| Google (Gemini CLI) | its non-interactive prompt flag, an approval mode that refuses edits, and its include-directories flag; confirm all three in `gemini --help` before the first run, since the flags have changed between releases |

A brief that names files outside the repository, such as a rubric's `SKILL.md`,
needs their directory readable by the reviewer: `<dir>` above, and the Gemini
include flag. Codex's read-only sandbox already reads outside the workspace.

Before seating a provider, confirm its CLI is on `PATH` and signed in with a
one-line prompt. A missing or signed-out CLI is an empty seat to fill by the
fallback rule, not a reason to stop. For round 2+, start each re-seated reviewer fresh
with its original brief plus what changed and what was disputed.

Report the model the provider or CLI says it ran, not the one you asked for. Where a
CLI reports none, give the requested model and mark it unconfirmed.
