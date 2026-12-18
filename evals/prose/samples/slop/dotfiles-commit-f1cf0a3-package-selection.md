Let each machine choose which packages to stow

Not every package fits every machine. Some boxes already have their own
config at a package's target, and stowing over it fails or clobbers it.
Until now `make` stowed all seven packages everywhere.

A gitignored `packages.local` now lists the packages a given machine
wants, separated by spaces or newlines. With no such file, `make` stows
everything, which is still the right default for a fresh box.
`make PACKAGES=...` overrides the list for a single run.

The full list moves to `ALL`, and `PACKAGES` now defaults to the
contents of `packages.local`. `make status` walks `ALL` and labels any
package outside this machine's list "skipped here", so a deliberate
omission no longer looks like a missing install.

The choice is made per machine, not by OS detection. A package is
usually out of place because a real config already sits at its target,
not because of the platform. README and CLAUDE.md now document the file.
