"""Collect fixture-relative write evidence from a private Linux inotify queue."""

import ctypes
import os
import struct
import sys
from pathlib import Path

# linux/inotify.h
_MODIFY, _ATTRIB, _CLOSE_WRITE, _OPEN = 0x02, 0x04, 0x08, 0x20
_MOVED_FROM, _MOVED_TO, _CREATE, _DELETE = 0x40, 0x80, 0x100, 0x200
_DELETE_SELF, _MOVE_SELF = 0x400, 0x800
_UNMOUNT, _OVERFLOW, _IGNORED = 0x2000, 0x4000, 0x8000
_ISDIR = 0x40000000
_ENTRIES = _MOVED_FROM | _MOVED_TO | _CREATE | _DELETE
_WATCH = _MODIFY | _ATTRIB | _CLOSE_WRITE | _ENTRIES | _DELETE_SELF | _MOVE_SELF
_LOST = _DELETE_SELF | _MOVE_SELF | _UNMOUNT | _OVERFLOW | _IGNORED
_HEADER = struct.Struct("iIII")


class FixtureMutations:
    def __init__(self, root: Path):
        self.directories = {}
        self.stream = None
        if sys.platform != "linux":
            return
        try:
            libc = ctypes.CDLL(None)
            fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
            if fd < 0:
                return
            self.stream = os.fdopen(fd, "rb", buffering=0)
            self._watch(root, Path(), libc)
        except (AttributeError, OSError):
            self.close()

    def _watch(self, root, relative, libc):
        path = root / relative
        wd = libc.inotify_add_watch(self.stream.fileno(), os.fsencode(path), _WATCH)
        if wd < 0 or wd in self.directories:
            raise OSError(f"Cannot monitor {path}")
        self.directories[wd] = relative
        for child in path.iterdir():
            if child.is_symlink():
                raise OSError(f"Unexpected fixture link {child}")
            if child.is_dir() and child != root / ".git":
                self._watch(root, relative / child.name, libc)

    def close(self):
        if self.stream is not None:
            self.stream.close()
            self.stream = None

    def drain(self) -> set[str] | None:
        """None marks lost coverage, including the race when adding a new subtree."""
        if self.stream is None:
            return None
        paths = set()
        writable = set()
        try:
            while data := os.read(self.stream.fileno(), 65536):
                offset = 0
                while offset < len(data):
                    wd, mask, _, size = _HEADER.unpack_from(data, offset)
                    offset += _HEADER.size
                    if mask & _LOST or wd not in self.directories or offset + size > len(data):
                        return None
                    if mask & _ISDIR:
                        if mask & _ENTRIES:
                            return None
                    else:
                        name = os.fsdecode(data[offset:offset + size].rstrip(b"\0"))
                        path = str(self.directories[wd] / name)
                        if mask & _CLOSE_WRITE:
                            writable.add(path)
                        else:
                            paths.add(path)
                    offset += size
        except BlockingIOError:
            # mmap can change bytes without IN_MODIFY. Opening for write
            # alone proves neither a mutation nor its absence.
            return None if writable - paths else paths
        except (OSError, struct.error):
            return None
        return None


def watch_opens(paths: list[Path]):
    """An empty queue rules out target opens. Any event leaves the question open."""
    if sys.platform != "linux" or not paths:
        return None
    try:
        libc = ctypes.CDLL(None)
        fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if fd < 0:
            return None
        stream = os.fdopen(fd, "rb", buffering=0)
        for path in paths:
            if libc.inotify_add_watch(fd, os.fsencode(path), _OPEN | _MOVE_SELF | _DELETE_SELF) < 0:
                stream.close()
                return None
        return stream
    except (AttributeError, OSError):
        return None
