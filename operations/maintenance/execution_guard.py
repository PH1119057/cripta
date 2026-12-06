"""Fail-closed service-side guard; no mutation, no job start."""
from __future__ import annotations

import os
import stat
import sys
from pathlib import Path


def check(fence: Path) -> int:
    """0 = no pending fence, 1 = deployment pending, 255 = invalid state."""
    try:
        if not fence.is_absolute() or fence.name != 'deployment.pending':
            return 255
        fd = os.open(fence.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            parent = os.fstat(fd)
            if parent.st_uid != 0 or parent.st_gid != 0 or parent.st_mode & 0o022:
                return 255
            try:
                entry = os.stat(fence.name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                return 0
            if not stat.S_ISREG(entry.st_mode) or entry.st_uid != 0 or entry.st_nlink != 1:
                return 255
            return 1
        finally:
            os.close(fd)
    except OSError:
        return 255


if __name__ == '__main__':
    raise SystemExit(check(Path(sys.argv[1])) if len(sys.argv) == 2 else 255)
