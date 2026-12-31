"""Linux filesystem boundary shared by Claude and fixture assertions."""

import os
import subprocess
from pathlib import Path

from eval_harness import Invocation


def sandbox(*, network: bool = False) -> list[str]:
    # No host root, home, temp, process tree, or user sockets. Bind the system
    # runtime and its loader aliases on merged-/usr Linux distributions.
    args = ["/usr/bin/bwrap", "--die-with-parent", "--new-session", "--unshare-all",
            "--ro-bind", "/usr", "/usr", "--tmpfs", "/usr/local",
            "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    for path in ("/bin", "/sbin", "/lib", "/lib64"):
        if Path(path).exists():
            args += ["--ro-bind", path, path]
    if network:
        args += ["--share-net"]
        for path in ("/etc/resolv.conf", "/etc/hosts", "/etc/ssl/certs/ca-certificates.crt"):
            if Path(path).is_file():
                args += ["--ro-bind", path, path]
    return args


def check_sandbox() -> None:
    try:
        subprocess.run([*sandbox(), "--", "/bin/true"], env={"PATH": os.defpath},
                       check=True, capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as err:
        raise ValueError("eval isolation requires /usr/bin/bwrap and working Linux namespaces") from err


def shell_assertion(command: str) -> Invocation:
    # The runner starts us in scratch. Its contents may now include model-written
    # Python, Git hooks or symlinks. Never reuse the adapter's home or network.
    args = [*sandbox(), "--dir", "/home/eval", "--ro-bind", ".", "/fixture",
            "--chdir", "/fixture", "--", "/bin/sh", "-c", command]
    return Invocation(tuple(args), {"PATH": os.defpath, "HOME": "/home/eval"})
