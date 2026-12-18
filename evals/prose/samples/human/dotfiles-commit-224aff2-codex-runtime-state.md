chore(codex): ignore Codex runtime state in the package

~/.codex is a folded stow link to codex/.codex, so Codex writes its auth
token, databases, and logs into the repo. Track only AGENTS.md and the
suite's skill links so the token cannot be committed.
