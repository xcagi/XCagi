"""File identity of the host-selected Python used by an approved native pytest call."""

from __future__ import annotations

import hashlib
import os
import stat
import sys
from contextlib import contextmanager
from pathlib import Path


class InterpreterIdentityError(ValueError):
    """The original approval cannot authorize starting this interpreter."""


def _open_file(name: str, flags: int) -> int:
    return os.open(name, flags | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))


def _file_state(info: os.stat_result) -> tuple[int, ...]:
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


@contextmanager
def checked_interpreter(program: str, *, expected: dict | None = None):
    """Keep the verified file open across spawn; preserve the selected venv's argv[0]."""
    if sys.platform not in {"darwin", "win32"} and not sys.platform.startswith("linux"):
        raise InterpreterIdentityError("host Python identity is unsupported on this platform")
    try:
        path = Path(program)
        if not path.is_absolute():
            raise InterpreterIdentityError("host Python must have an absolute path")
        resolved = path.resolve(strict=True)
        stream = open(path, "rb", opener=_open_file)
    except (OSError, RuntimeError) as exc:
        raise InterpreterIdentityError("host Python cannot be opened for verification") from exc
    with stream:
        try:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_ino <= 0 or not os.access(path, os.X_OK):
                raise InterpreterIdentityError(
                    "host Python has no verifiable executable file identity"
                )
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
            # Windows derives executable mode differently for stat(path) and
            # fstat(fd). Reopen the launch path and compare like-for-like handles.
            with open(path, "rb", opener=_open_file) as named:
                if (
                    _file_state(info) != _file_state(os.fstat(stream.fileno()))
                    or _file_state(info) != _file_state(os.fstat(named.fileno()))
                    or resolved != path.resolve(strict=True)
                ):
                    raise InterpreterIdentityError("host Python changed during verification")
            launch = {}
            if sys.platform.startswith("linux"):
                descriptor = f"/proc/self/fd/{stream.fileno()}"
                if not os.path.samestat(info, os.stat(descriptor)):
                    raise InterpreterIdentityError("host Python descriptor cannot be verified")
                launch = {"executable": descriptor, "pass_fds": (stream.fileno(),)}
            identity = {
                "path": os.path.normcase(os.path.abspath(path)),
                "resolved_path": os.path.normcase(str(resolved)),
                "device": info.st_dev,
                "inode": info.st_ino,
                "size": info.st_size,
                "sha256": digest,
                "launch_binding": "linux-fd" if launch else "path-recheck",
            }
            if expected is not None and expected != identity:
                raise InterpreterIdentityError(
                    "host Python differs from the original pytest approval"
                )
        except (OSError, RuntimeError) as exc:
            raise InterpreterIdentityError("host Python identity cannot be verified") from exc
        yield identity, launch


def interpreter_identity(program: str) -> dict:
    with checked_interpreter(program) as (identity, _):
        return identity
