# Multi-harness baseline, December 30, 2026

## Accepted baseline

The runner compared `77d53da` with `5de9f3d` on a clean checkout with
identical shared skills. It exited 0 after 786 initial calls and 100
confirmation calls. Neither harness confirmed a regression or a fix.
All 82 cases matched the coverage inventory.

| Harness | Pass | Fail | Unstable | Inconclusive | Unsupported | N/A |
|---|---:|---:|---:|---:|---:|---:|
| Claude Code 2.1.358 | 75 | 6 | 1 | 0 | 0 | 0 |
| Codex CLI 0.180.0 | 46 | 2 | 1 | 0 | 25 | 8 |

Claude used `claude-sonnet-5-6`. Codex used ChatGPT sign-in and its default
model, whose identifier the stream omitted. Both used default effort.

Both heads passed 46 cases. Claude alone passed the planted design audit
and frontend-token implementation. Codex failed the audit in all six runs.
For frontend tokens, each revision passed one of two counted runs. The CLI
left a command execution unfinished in the event stream on each side, so
the runner excluded those two attempts. Interpret this result cautiously.
The expand-contract comparison was uncertain because Codex remained
unstable after confirmation. The other 33 cases lacked comparable coverage.

Claude failed both revisions on `routing/frontend-engineer-2`,
`routing/security-analyst`, `routing/fork`, `routing/none-10`,
`behavior/prose-pr-description`, and `behavior/prose-ticket`.
The skill-reviewer route remained unstable.

To reproduce the accepted run, check out `5de9f3d`, authenticate both CLIs,
and run the following command from the repository root.

```sh
scripts/run-evals.py --base 77d53da --harness all --runs 3 --jobs 4
```

## Superseded initial measurement

The runner compared `77d53da` with `9a58fce`. Both revisions used the same
skill content. The runner made 786 initial CLI runs and 60 confirmation runs.
It exited 2 because Codex lost evidence on 39 cases. Treat this measurement
as incomplete. Neither harness reported a confirmed regression or fix.

| Harness | Pass | Fail | Unstable | Inconclusive | Unsupported | N/A |
|---|---:|---:|---:|---:|---:|---:|
| Claude Code 2.1.358 | 76 | 4 | 2 | 0 | 0 | 0 |
| Codex CLI 0.180.0 | 7 | 1 | 1 | 1 | 64 | 8 |

Claude reported `claude-sonnet-5-6`. Codex used ChatGPT sign-in and its
default model. The stream omitted the model identifier. Both used default
effort. Seven cases passed on both heads. The planted design audit passed
only on Claude. Two comparisons were uncertain and 72 lacked comparable
evidence.

Claude failed both revisions on the second frontend engineer routing case,
security analyst routing, PR description prose, and ticket prose. Codex
failed both revisions on the planted design audit.

### Evidence gaps

Of 64 unsupported Codex cases, the inventory anticipated 25. The parser
missed skill reads in 36 routing cases and the composed review. It could
not establish edit history in the ambiguity and test-first cases. Three
frontend-token runs ended with incomplete event evidence.

The original parser recognized only standalone literal reads. In a follow-up
check, matching batched reads to the selected skill's text restored all four
`routing/why` runs. This check does not change the original scores.

### Reproduction

From a checkout of `9a58fce` with both CLIs authenticated, run:

```sh
scripts/run-evals.py --base 77d53da --harness all --runs 3 --jobs 4
```
