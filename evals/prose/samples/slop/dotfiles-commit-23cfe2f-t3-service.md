Replace t3-serve unit with T3 Code's own background service

The t3code package stowed a start script and a systemd user unit that ran
`npx t3@latest serve`. A server not started by t3's launcher reports that
it cannot update itself, so remote clients could only offer a manual
update. T3 Code now ships its own service (`t3 service install`), which
does not have this limit.

t3code is no longer a stow package. It stays in ALL/packages.local as a
switch: selecting it makes `make install` run the new `t3-service` target,
which:

- retires the old t3-serve unit when it is still loaded: stops it, unlinks
  the unit, start script, and default.target.wants entry (warning on real
  files rather than deleting them), and reloads systemd
- installs the t3 launcher via `npx t3@latest install` when missing
- runs `t3 service install` (systemd user unit on Linux, launchd on macOS)
- warns when linger is off, if loginctl exists

STOW_PKGS filters t3code out of the stow loop, and `make status` reports
the service status from `t3 service status` for it instead of stow state.

README and CLAUDE.md drop the t3-serve files and document the new
service: PATH from a login run of the user manager's $SHELL (and how to
fix a stale SHELL after chsh), migration steps (quit SSH-connected
desktop apps first, run over SSH rather than a T3 Code terminal), and
`t3` commands for operations and remote access.
