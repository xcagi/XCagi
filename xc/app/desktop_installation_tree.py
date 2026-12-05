"""Reproducible digest of all entries in one packaged Electron installation."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from collections import deque
from pathlib import Path

_MAX_ENTRIES = 100_000
_MAX_BYTES = 16 * 1024**3
_MAX_PATH_BYTES = 4096
_MAX_DEPTH = 64
_MAX_SYMLINKS = 40


def _installation_root(binary: Path, platform: str) -> Path:
    backend = binary.parent
    if backend.name in {"_internal", "xcagi-backend"} and backend.parent.name == "backend":
        backend = backend.parent
    resources = backend.parent
    if backend.name == "backend":
        if (
            platform == "win32"
            and binary.name == "xcagi-backend.exe"
            and resources.name.lower() == "resources"
        ):
            return resources.parent
        if (
            platform == "darwin"
            and binary.name == "xcagi-backend"
            and resources.name == "Resources"
            and resources.parent.name == "Contents"
            and resources.parent.parent.suffix == ".app"
        ):
            return resources.parent.parent
    raise ValueError("Unknown managed desktop installation layout")


def _stamp(info: os.stat_result) -> tuple[int, ...]:
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _hash_file(path: Path, observed: os.stat_result) -> str:
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    with os.fdopen(os.open(path, flags), "rb") as stream:
        before = os.fstat(stream.fileno())
        if _stamp(before) != _stamp(observed) or not stat.S_ISREG(before.st_mode):
            raise ValueError("Desktop installation file changed before verification")
        # A concurrently growing file cannot make the verifier read past its budget.
        remaining = before.st_size
        result = hashlib.sha256()
        while remaining:
            chunk = stream.read(min(1024**2, remaining))
            if not chunk:
                raise ValueError("Desktop installation file truncated")
            result.update(chunk)
            remaining -= len(chunk)
        if stream.read(1) or _stamp(os.fstat(stream.fileno())) != _stamp(before):
            raise ValueError("Desktop installation file changed during verification")
        return result.hexdigest()


def _verify_link(name: str, entries: dict[str, tuple[str, int, str]]) -> None:
    # Resolve against the inventory without opening a link. Framework aliases
    # may traverse Versions/Current, which itself is a relative symlink.
    parts = name.split("/")[:-1]
    pending = deque([name.rsplit("/", 1)[-1]])
    hops = 0
    while pending:
        component = pending.popleft()
        if component in {"", "."}:
            continue
        if component == "..":
            if not parts:
                raise ValueError("Desktop installation link escapes root")
            parts.pop()
            continue
        parts.append(component)
        key = "/".join(parts)
        item = entries.get(key)
        if item is None:
            raise ValueError("Desktop installation link is dangling")
        kind, _, value = item
        if kind == "link":
            hops += 1
            if hops > _MAX_SYMLINKS or value.startswith("/"):
                raise ValueError("Desktop installation link is absolute or cyclic")
            parts.pop()
            pending.extendleft(reversed(value.split("/")))
        elif pending and kind != "dir":
            raise ValueError("Desktop installation link crosses a non-directory")
    target = "/".join(parts)
    if not target or name.startswith(target + "/"):
        raise ValueError("Desktop installation link points to an ancestor")


def installation_tree_sha256(
    binary: Path, platform: str, *, expected_backend: tuple[str, str, str] | None = None
) -> str:
    """Hash file contents, directory entries, modes and internal macOS link text."""
    root = _installation_root(binary, platform)
    if not root.is_absolute() or root == Path(root.anchor) or root.resolve(strict=True) != root:
        raise ValueError("Invalid managed installation root")
    root_info = root.lstat()
    if (
        not stat.S_ISDIR(root_info.st_mode)
        or getattr(root_info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError("Invalid managed installation root")
    observed = {"": _stamp(root_info)}
    entries: dict[str, tuple[str, int, str]] = {"": ("dir", stat.S_IMODE(root_info.st_mode), "")}
    pending = [root]
    total = 0
    while pending:
        directory = pending.pop()
        directory_key = "" if directory == root else directory.relative_to(root).as_posix()
        if _stamp(directory.lstat()) != observed[directory_key]:
            raise ValueError("Desktop installation directory changed before verification")
        with os.scandir(directory) as children:
            for child in children:
                path = Path(child.path)
                local = path.relative_to(root)
                name = local.as_posix()
                if (
                    len(entries) >= _MAX_ENTRIES
                    or len(local.parts) > _MAX_DEPTH
                    or len(name.encode("utf-8")) > _MAX_PATH_BYTES
                ):
                    raise ValueError("Desktop installation exceeds verification limits")
                # Windows DirEntry.stat does not supply file/volume IDs or link counts.
                info = path.lstat()
                if (
                    not info.st_ino
                    or info.st_dev != root_info.st_dev
                    or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                ):
                    raise ValueError("Desktop installation crosses a volume or reparse point")
                observed[name] = _stamp(info)
                mode = stat.S_IMODE(info.st_mode)
                if stat.S_ISDIR(info.st_mode):
                    entries[name] = ("dir", mode, "")
                    pending.append(path)
                elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    total += info.st_size
                    if total > _MAX_BYTES:
                        raise ValueError("Desktop installation exceeds verification byte limit")
                    file_hash = _hash_file(path, info)
                    if (
                        path == binary
                        and expected_backend is not None
                        and expected_backend != (str(info.st_dev), str(info.st_ino), file_hash)
                    ):
                        raise ValueError("Desktop backend installation changed")
                    entries[name] = ("file", mode, file_hash)
                elif stat.S_ISLNK(info.st_mode) and platform == "darwin":
                    value = os.readlink(path)
                    if len(value.encode("utf-8")) > _MAX_PATH_BYTES:
                        raise ValueError("Desktop installation link exceeds verification limits")
                    entries[name] = ("link", mode, value)
                else:
                    raise ValueError("Desktop installation contains a special file or link")
    if entries.get(binary.relative_to(root).as_posix(), (None,))[0] != "file":
        raise ValueError("Desktop installation lacks its backend executable")
    result = hashlib.sha256(b"xcagi.desktop-installation-tree.v1\x00")
    for name in sorted(entries):
        if _stamp((root / name).lstat()) != observed[name]:
            raise ValueError("Desktop installation changed during verification")
        if entries[name][0] == "link":
            _verify_link(name, entries)
        record = json.dumps([name, *entries[name]], ensure_ascii=True, separators=(",", ":"))
        result.update(record.encode("ascii") + b"\n")
    return result.hexdigest()
