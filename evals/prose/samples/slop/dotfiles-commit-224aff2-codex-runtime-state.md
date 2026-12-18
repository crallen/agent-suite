Ignore Codex runtime state in codex stow package

~/.codex is a folded stow link to codex/.codex, so Codex writes its
auth token, databases, logs, and caches directly into the repo.
Ignore everything under codex/.codex except AGENTS.md and the
suite's skill links, and exclude Codex's bundled .system skills.
