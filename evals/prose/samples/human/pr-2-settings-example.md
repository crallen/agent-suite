`~/.claude/settings.json` carries machine-local state — which plugins and marketplaces a given box enables — so tracking it in a public repo means a private work marketplace path would land there too.

The suite now ships the example; `dotfiles` gitignores the live file and bootstraps from it. The README calls out the failure mode, which is quiet: skip the copy and Stow leaves `~/.claude/settings.json` absent, taking the `.env` and private-key deny list with it.
