# Installations use pinned, immutable versions

The suite used to reach each harness as a Git submodule of dotfiles, linked into
place with GNU Stow, so one checkout served both as the live configuration and as
the development workspace. Every branch switch or edit in it reached all three
harnesses at once, dotfiles needed a commit for most suite changes, and a missing
source could make reconciliation remove links before failing. The suite now
installs itself: an installer in this repository exports one verified commit into
a read-only version directory under `$XDG_DATA_HOME/agent-suite/versions/<sha>`,
links each harness to it through a per-harness activation link, and records every
link it owns in a manifest, so it removes only what it can prove it created.
Dotfiles will pin that commit by its full SHA in a lock file instead of carrying
the submodule. A development override will let a developer point one harness at a checkout
while the others stay on the stable version.

## Considered Options

- **Keep the submodule.** It keeps nested Git operations in dotfiles and the
  coupling between the workspace and every harness.
- **Copy files into each harness.** Each harness would hold its own copy, which
  duplicates ownership and leaves no offline rollback to a known revision.
- **Track the default branch.** Upgrades would arrive unreviewed; an exact pin
  lets the owner batch them and roll back.

## Consequences

Edits in a checkout reach a harness only once they are committed and installed,
or through a development override. Installed versions carry no Git metadata or
maintenance scripts, so suite-maintenance workflows run from a suite checkout.
Retained versions will serve offline rollback, pruned only when nothing
references them.
