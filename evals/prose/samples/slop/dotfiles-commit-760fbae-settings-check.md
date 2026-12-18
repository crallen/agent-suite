Add git hooks and verify settings.json deny rules in make check

Stow says nothing when the gitignored claude/.claude/settings.json is
missing. When it is missing, the deny list that guards .env files and
private keys is gone too. make check now catches that case. The commit
also tracks pre-commit hooks so the checks run without anyone having to
remember them.

- scripts/links.py: add check_settings(). It fails when settings.json is
  missing, unreadable, or lacks any deny rule from the suite's
  settings.json.example. Other keys stay machine-local and are not
  compared. The check is skipped when the claude package isn't stowed.
- .githooks/pre-commit: run `make check` when a commit touches a suite
  package (claude/, codex/, opencode/) or the agent-suite pointer.
- Makefile: add `make hooks`, which sets core.hooksPath to .githooks in
  both this repo and the suite. `make install` now runs it after
  seed-settings. `make check` warns when core.hooksPath is unset.
  suite-check fails early with a pointer to uv when uv isn't installed.
  seed-settings gets a help string.
- CLAUDE.md: document the settings check, the hooks, and the uv
  prerequisite. Update the install description.
