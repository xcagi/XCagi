"""Nonblocking process locks for shared Mod installation and receipt state."""

import errno
import os
import stat
import sys
from contextlib import contextmanager
from pathlib import Path
from threading import local
from typing import Iterator

_bundle_owners = local()


@contextmanager
def reserve_bundle_member(directory: Path) -> Iterator[None]:
    """Reserve the existing receipt lock across preflight recheck, apply and undo."""
    key = (os.getpid(), directory.resolve())
    with state_lock(directory):
        previous = getattr(_bundle_owners, "keys", ())
        _bundle_owners.keys = (*previous, key)
        try:
            yield
        finally:
            _bundle_owners.keys = previous


@contextmanager
def state_lock(directory: Path, *, join_caller: bool = False) -> Iterator[None]:
    key = (os.getpid(), directory.resolve())
    held = getattr(_bundle_owners, "held", ())
    if key in getattr(_bundle_owners, "keys", ()) or (join_caller and key in held):
        yield
        return
    path = directory / ".state.lock"
    if path.is_symlink():
        raise OSError("Invalid Mod state lock")
    # O_NOFOLLOW closes the check/use window: a symlink swapped in after the
    # lstat above makes the open fail instead of locking an attacker's target.
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        handle = os.fdopen(fd, "r+b")
    except OSError:
        os.close(fd)
        raise
    with handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise OSError("Invalid Mod state lock")
        handle.seek(0)
        if not handle.read(1):
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        if sys.platform == "win32":
            import msvcrt

            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                if exc.errno == errno.EACCES:
                    raise BlockingIOError(errno.EAGAIN, "Mod state lock is busy") from exc
                raise
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        _bundle_owners.held = (*held, key)
        try:
            yield
        finally:
            _bundle_owners.held = held
            handle.seek(0)
            if sys.platform == "win32":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
