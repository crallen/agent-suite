#!/usr/bin/env python3
"""Entry point of the agent-suite installer.

    python3 scripts/install.py install [--harness NAME]... [--revision REV] [--dry-run] [--json]

From a suite checkout, `install` exports the checkout's committed revision
into the version store and runs that exported installer; other commands go
to the installed CLI. Inside an installed version, reached through the
`agent-suite` launcher, it runs the commands of that version. See
`install_bootstrap` and `install_cli`.

This file stays parseable by any Python 3 so an older interpreter gets
setup instructions and exit 2 instead of a syntax error; the installer
modules it loads need Python 3.12+.
"""

import sys

REQUIRED = (3, 12)


def main():
    if sys.version_info < REQUIRED:
        sys.stderr.write(
            "agent-suite: error: Python %d.%d or newer is required, but %s is %d.%d.\n"
            "Install Python %d.%d+ (for example from your package manager, Homebrew or python.org)\n"
            "and rerun this command with that interpreter, such as: python3.12 scripts/install.py install\n"
            % (REQUIRED + (sys.executable or "python3",) + tuple(sys.version_info[:2]) + REQUIRED))
        return 2
    # Installed versions are sealed read-only; never try to cache bytecode in them.
    sys.dont_write_bytecode = True
    import os
    import install_bootstrap
    return install_bootstrap.main(sys.argv[1:], os.environ)


if __name__ == "__main__":
    sys.exit(main())
