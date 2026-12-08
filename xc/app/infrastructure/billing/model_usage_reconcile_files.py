"""File handling for offline usage-summary reconciliation. Never open a source with SQLite."""

from __future__ import annotations

import ctypes
import hashlib
import os
import stat
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO


def _path(path: Path) -> Path:
    path = Path(path).absolute()
    for part in (*reversed(path.parents), path):
        # Path.is_junction only exists from Python 3.12 onward.
        if os.name == "nt":
            try:
                reparse = part.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
            except FileNotFoundError:
                reparse = False
        else:
            reparse = False
        if reparse or part.is_symlink():
            raise ValueError(f"Symlink or junction is not allowed: {part}")
    return Path(os.path.abspath(path))


def _no_sidecars(path: Path) -> None:
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = path.with_name(path.name + suffix)
        try:
            sidecar.lstat()
        except FileNotFoundError:
            continue
        raise ValueError(
            f"SQLite sidecar present ({sidecar.name}); supply a standalone offline backup"
        )


def _identity(st: os.stat_result) -> tuple[int, ...]:
    return (
        st.st_dev,
        st.st_ino,
        st.st_mode,
        st.st_nlink,
        st.st_size,
        st.st_mtime_ns,
        st.st_ctime_ns,
    )


def _read_stable(path: Path, destination: BinaryIO | None = None) -> str:
    """Hash and optionally copy the same stream. Refuse moved, linked or changing files."""
    path = _path(path)
    _no_sidecars(path)
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise ValueError(f"Expected a regular, single-link file: {path}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    flags |= getattr(os, "O_BINARY", 0)
    digest = hashlib.sha256()
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if _identity(before) != _identity(os.fstat(stream.fileno())):
            raise ValueError(f"File changed while opening: {path}")
        while block := stream.read(1024 * 1024):
            digest.update(block)
            if destination is not None:
                destination.write(block)
        if _identity(before) != _identity(os.fstat(stream.fileno())):
            raise ValueError(f"File changed during read: {path}")
    if _identity(before) != _identity(_path(path).lstat()):
        raise ValueError(f"File was replaced during read: {path}")
    _no_sidecars(path)
    return digest.hexdigest()


def file_sha256(path: Path) -> str:
    return _read_stable(path)


@contextmanager
def staged_source(source: Path) -> Iterator[tuple[Path, str]]:
    """Copy a quiescent standalone ledger before opening SQLite on the private copy."""
    # Resolve the system's trusted temp root (e.g. /var on macOS) before creating files.
    with tempfile.TemporaryDirectory(dir=Path(tempfile.gettempdir()).resolve()) as temp:
        destination = Path(temp) / "source.sqlite3"
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
        fd = os.open(destination, flags, 0o600)
        with os.fdopen(fd, "wb") as out:
            digest = _read_stable(source, out)
        yield destination, digest


def _sync_directory(path: Path) -> None:
    if os.name == "posix":
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _workspace(path: Path) -> Path:
    path = _path(path)
    st = path.stat()
    if not stat.S_ISDIR(st.st_mode):
        raise ValueError(f"Expected a workspace directory: {path}")
    if os.name == "posix" and (st.st_uid != os.geteuid() or st.st_mode & 0o022):
        raise ValueError(
            f"Choose an owned workspace without group or public write permission: {path}"
        )
    return path


@contextmanager
def workspace_stage(workspace: Path) -> Iterator[Path]:
    workspace = _path(workspace)
    workspace.mkdir(mode=0o700, parents=True, exist_ok=True)
    workspace = _workspace(workspace)
    _sync_directory(workspace.parent)
    with tempfile.TemporaryDirectory(prefix=".reconcile-", dir=workspace) as stage:
        yield Path(stage)


def _rename_new(source: Path, dest: Path) -> None:
    """A single non-overwriting rename leaves no hardlink window if killed mid-publish."""
    if os.name == "nt":
        os.rename(source, dest)  # Windows rename fails on an existing destination.
        return
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        # AT_FDCWD, RENAME_NOREPLACE (Linux).
        result = libc.renameat2(-100, os.fsencode(source), -100, os.fsencode(dest), 1)
    elif sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        # RENAME_EXCL (macOS).
        result = libc.renamex_np(os.fsencode(source), os.fsencode(dest), 4)
    else:
        raise OSError("This platform does not support atomic no-overwrite publication")
    if result:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(dest))


def _confirm_existing(target: Path, expected_hash: str) -> None:
    if file_sha256(target) != expected_hash:
        raise ValueError(f"Existing output differs; refusing to overwrite: {target}")
    _sync_directory(target.parent)


def publish_verified(candidate: Path, target: Path, expected_hash: str) -> bool:
    """Publish a new independent file; return False on a verified identical replay."""
    candidate = _path(candidate)
    target = _path(target)
    _workspace(target.parent)
    _no_sidecars(target)
    if candidate == target:
        raise ValueError("Candidate and output must be distinct files")
    if target.exists():
        if target.samefile(candidate):
            raise ValueError("Candidate and output must be distinct files")
        if file_sha256(candidate) != expected_hash:
            raise ValueError("Candidate digest does not match the expected SHA-256")
        _confirm_existing(target, expected_hash)
        return False
    # Copy beside the output so the final rename cannot cross filesystems.
    descriptor, name = tempfile.mkstemp(prefix=".reconcile-publish-", dir=target.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as out:
            if _read_stable(candidate, out) != expected_hash:
                raise ValueError("Candidate digest does not match the expected SHA-256")
            out.flush()
            os.fsync(out.fileno())
        if file_sha256(temporary) != expected_hash:
            raise ValueError("Staged publication failed its SHA-256 readback")
        _no_sidecars(target)
        try:
            _rename_new(temporary, target)
        except FileExistsError:
            _confirm_existing(target, expected_hash)
            return False
        _sync_directory(target.parent)
        return True
    finally:
        temporary.unlink(missing_ok=True)
