**Title:** `feat(claude): add settings.json.example as the seed for ~/.claude/settings.json`

## Summary

Adds `platforms/claude/settings.json.example`, a tracked template for Claude Code's `~/.claude/settings.json`, and documents how `dotfiles` uses it.

The live settings file stays untracked on purpose. Plugin and marketplace choices are per machine. For example, a work laptop may need to register a private marketplace, and that path shouldn't end up in a public repo. The example holds only the settings worth carrying to every new machine.

## What's in the example

- **Secret-file deny list.** `Read` denies for:
  - `.env` variants, `.envrc` and `.npmrc`, both at the repo root and nested (`**/`)
  - Private keys and certs (`*.pem`, `*.key`, `*.p12`, `*.pfx`, `id_rsa*`, `id_ed25519*`, `id_ecdsa*`)
  - Terraform vars (`*.tfvars`, `*.tfvars.json`)
  - Cloud credentials (`credentials*.json`, `service-account*.json`)
  - Secrets files and directories (`secrets*.{yaml,yml,json}`, `secrets/**`)
- **Plugins:** `frontend-design` and `rust-analyzer-lsp` from `claude-plugins-official`.
- **Runtime preferences:**
  - `defaultMode: auto` and `effortLevel: high`
  - Fullscreen TUI
  - Empty commit/PR attribution
  - Auto-memory off
  - Cron disabled via `CLAUDE_CODE_DISABLE_CRON`
- **Disabled features:** bundled skills, workflows, remote control, claude.ai connectors and artifacts.

## README changes

- The repo layout tree now lists `settings.json.example` under `platforms/claude/`.
- A new **Claude Code settings** section explains:
  - why the live file is machine-local and gitignored in `dotfiles`
  - that `dotfiles` copies the example into the Stow package on `make install` when no settings file exists yet
  - why that guard matters: Stow doesn't warn when the file is missing, so without the guard a fresh machine would stow cleanly with no settings file and no secret-file deny list
  - that nothing syncs the two files afterwards, so the example has to be updated by hand when a setting should carry over

## Notes for reviewers

- `skipDangerousModePermissionPrompt: true` and `defaultMode: auto` together mean less friction but also less prompting. Confirm this is the default every new machine should get.
- The deny list only covers `Read`. It does not stop shell access such as `cat .env` through Bash. It's a guardrail, not a sandbox.
- The `dotfiles` side (the `make install` copy step and the gitignore entry) lands in a separate PR in that repo.

## Testing

- [ ] `settings.json.example` is valid JSON (`jq . platforms/claude/settings.json.example`)
- [ ] On a fresh machine, `make install` in `dotfiles` creates `~/.claude/settings.json` from the example
- [ ] With an existing `settings.json`, `make install` leaves it untouched
- [ ] Claude Code refuses to read a test `.env` file
