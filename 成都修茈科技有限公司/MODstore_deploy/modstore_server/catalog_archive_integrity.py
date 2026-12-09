"""Resolve only immutable catalog archive bytes matching their published SHA256."""

from __future__ import annotations

import hashlib
import stat
from functools import lru_cache
from pathlib import Path
from typing import Any


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _identity(info: Any) -> tuple[int, int, int, int, int]:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


@lru_cache(maxsize=8192)
def _browse_sha256(path: Path, identity: tuple[int, int, int, int, int]) -> str:
    """Reuse only a stable archive digest in read-only browse projections."""
    digest = sha256_file(path)
    after = path.lstat()
    if not stat.S_ISREG(after.st_mode) or _identity(after) != identity:
        raise OSError("catalog archive changed during digest calculation")
    return digest


def archive_path(
    filename: Any,
    expected_sha256: Any,
    roots: tuple[Path, ...],
    *,
    reuse_browse_digest: bool = False,
) -> Path | None:
    name = str(filename or "").strip()
    digest = str(expected_sha256 or "").strip().lower()
    if not name or Path(name).name != name or "\\" in name:
        return None
    if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
        return None
    for root in roots:
        path = root / name
        try:
            before = path.lstat()
            if not stat.S_ISREG(before.st_mode):
                continue
            identity = _identity(before)
            actual = _browse_sha256(path, identity) if reuse_browse_digest else sha256_file(path)
            if actual != digest:
                continue
            after = path.lstat()
            if stat.S_ISREG(after.st_mode) and identity == _identity(after):
                return path
        except OSError:
            continue
    return None
