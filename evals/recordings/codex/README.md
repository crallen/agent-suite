# Codex CLI recordings

Captured on 2026-12-30 with codex-cli 0.180.0 in a scratch directory using
the installed CLI's existing sign-in. No credentials were copied. These are
stream samples only. They do not verify API-key authentication, configuration
isolation, or automatic routing to installed skills.

Each capture used a fresh invocation of
`codex exec --ignore-user-config --ephemeral --no-subagents --no-read-memories --json --skip-git-repo-check`.
The sandbox was read-only except for the workspace-write edit. Only stdout
was retained. Thread UUIDs were replaced with a fixed UUID and the absolute
scratch path with `$FIXTURE`. Item IDs are local to each stream.

- `routing.jsonl` reads the fixture's alpha skill, then alpha and beta in one
  command. The prompt requested these reads. The completed command shows the
  paths, exit code and contents. There is no separate skill-load event.
- `no-route.jsonl` lists the skills, reads a reference and tests for an absent
  file. All three commands share one outer tool call. The failed test exits 1
  and the turn succeeds. Neither the listing nor the reference establishes
  a skill load. The stream cannot rule out reads outside visible commands.
- `edit.jsonl` updates note.txt and adds copy.txt in one patch, then reads both.
  One file-change item lists paths and kinds without a diff or evidence of
  strict order between the two edits. The patch and verification command
  share an outer tool call.
- `error.jsonl` requests `-m no-such-model-xyz`. A metadata warning precedes
  a top-level error and a failed turn. The warning alone is not terminal.

Match starts and completions by item ID. Counting both, or counting the
outer tool call again for each nested command, inflates the routing window.
The successful streams distinguish commentary from the final answer by
phase and end with turn completion and usage. They expose no effective model,
reasoning effort, explicit parent ID or subagent evidence.
