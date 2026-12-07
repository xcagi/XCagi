"""Reversible snapshots and diff previews for employee file writes.

Snapshot metadata and the original bytes live under ``MODSTORE_RUNTIME_DIR``
(falling back to the system temp directory). Undo refuses to overwrite a file
that changed after the recorded write.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import logging
import os
import re
import stat
import tempfile
import uuid
from datetime import UTC, datetime
from itertools import islice
from pathlib import Path
from typing import Any

from filelock import FileLock

__all__ = [
    "build_unified_diff",
    "read_snapshot",
    "restore_snapshot",
    "save_snapshot",
    "snapshot_root",
]

_MAX_DIFF_LINES = 200
_MAX_SNAPSHOT_BYTES = 2 * 1024 * 1024
logger = logging.getLogger(__name__)


def snapshot_root(target: Path, context: dict[str, Any]) -> Path:
    base = os.environ.get("MODSTORE_RUNTIME_DIR") or tempfile.gettempdir()
    scope = [
        str(Path(context.get("workspace_root") or os.getcwd()).resolve()),
        str(target.resolve()),
        *(str(context.get(key) or "") for key in ("user_id", "tenant_id", "mod_id")),
    ]
    namespace = hashlib.sha256(json.dumps(scope).encode()).hexdigest()
    return Path(base) / "write-snapshots" / namespace


class SnapshotBudgetBlocked(OSError):
    """The host cannot admit another reversible write in this scope."""

    def __init__(self, reason: str, **usage: Any):
        super().__init__("快照未获准保存，文件未写入：" + reason)
        self.receipt = {"snapshot_status": "blocked", "snapshot_reason": reason, **usage}


def snapshot_write_lock(target: Path, context: dict[str, Any]) -> FileLock:
    """Serialize file writes/undo across all actor scopes sharing the same target."""
    lock_root = snapshot_root(target, context).parent / "locks"
    lock_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    identity = hashlib.sha256(os.fsencode(target.resolve())).hexdigest()
    return FileLock(lock_root / (identity + ".lock"), timeout=0)


def _scope_limits(root: Path) -> dict[str, int]:
    # The host supplies settings, never the employee's request/context.
    raw = os.environ.get("XCAGI_WRITE_SNAPSHOT_LIMITS", "")
    if not raw:
        return {}
    try:
        config = json.loads(raw)
        if not isinstance(config, dict):
            raise ValueError
        limits = config.get(root.name, {})
        if not isinstance(limits, dict) or set(limits) - {
            "max_count",
            "max_bytes",
            "max_age_seconds",
        }:
            raise ValueError
        if any(type(value) is not int or value < 0 for value in limits.values()):
            raise ValueError
    except (ValueError, TypeError) as exc:
        raise SnapshotBudgetBlocked("invalid_host_snapshot_budget") from exc
    return limits


def _valid_mode(value: Any) -> bool:
    return type(value) is int and 0 <= value <= 0o777


def _snapshot_created_at(meta: Any, expected_id: str) -> datetime:
    if (
        not isinstance(meta, dict)
        or meta.get("snapshot_id") != expected_id
        or type(meta.get("existed")) is not bool
        or type(meta.get("pending")) is not bool
        or not isinstance(meta.get("path"), str)
        or not meta["path"]
        or not isinstance(meta.get("before_sha256"), str)
        or "after_sha256" not in meta
    ):
        raise ValueError("invalid snapshot metadata")
    before = meta["before_sha256"]
    after = meta["after_sha256"]
    if (
        meta["existed"]
        and not re.fullmatch(r"[0-9a-f]{64}", before)
        or not meta["existed"]
        and before
        or after is not None
        and (not isinstance(after, str) or not re.fullmatch(r"[0-9a-f]{64}", after))
    ):
        raise ValueError("invalid snapshot hash")
    if "before_mode" in meta or "after_mode" in meta:
        if (
            not meta["existed"]
            or not _valid_mode(meta.get("before_mode"))
            or "after_mode" not in meta
            or (after is None) != (meta["after_mode"] is None)
            or (after is not None and not _valid_mode(meta["after_mode"]))
        ):
            raise ValueError("invalid snapshot permission evidence")
    created = datetime.fromisoformat(meta["created_at"])
    if created.tzinfo is None:
        raise ValueError("snapshot timestamp has no offset")
    return created


def _snapshot_usage(root: Path, limits: dict[str, int], *, now: datetime) -> dict[str, int]:
    """Count only validated pairs. Unknown ownership or corruption blocks admission."""
    count = size = overdue = pending = 0
    candidates: dict[str, set[str]] = {}
    try:
        if root.is_symlink() or root.parent.is_symlink():
            raise ValueError
        for path in root.iterdir():
            match = re.fullmatch(r"([0-9a-f]{32})\.(json|bak)", path.name)
            if match:
                if not stat.S_ISREG(path.lstat().st_mode):
                    raise ValueError
                candidates.setdefault(match[1], set()).add(match[2])
        for snapshot_id, extensions in candidates.items():
            if extensions != {"json", "bak"}:
                raise ValueError
            path = root / (snapshot_id + ".json")
            backup = root / (snapshot_id + ".bak")
            if backup.stat().st_size > _MAX_SNAPSHOT_BYTES or path.stat().st_size > 65536:
                raise ValueError
            raw = path.read_bytes()
            meta = json.loads(raw)
            created = _snapshot_created_at(meta, snapshot_id)
            data = backup.read_bytes()
            before_hash = _sha256(data) if meta["existed"] else ""
            if (
                created > now
                or meta["before_sha256"] != before_hash
                or (not meta["existed"] and data)
            ):
                raise ValueError
            count += 1
            size += len(raw) + len(data)
            pending += int(meta["pending"])
            if (
                "max_age_seconds" in limits
                and (now - created).total_seconds() > limits["max_age_seconds"]
            ):
                overdue += 1
    except (OSError, KeyError, ValueError, TypeError, OverflowError) as exc:
        raise SnapshotBudgetBlocked("unverifiable_snapshot_scope") from exc
    return {
        "snapshot_count": count,
        "snapshot_bytes": size,
        "pending_count": pending,
        "past_retention_window": overdue,
    }


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def build_unified_diff(
    rel_path: str, before: str, after: str, *, max_lines: int = _MAX_DIFF_LINES
) -> tuple[list[str], bool]:
    """Return a unified diff and whether it was truncated."""
    lines = list(
        islice(
            difflib.unified_diff(
                before.splitlines(),
                after.splitlines(),
                fromfile=f"a/{rel_path}",
                tofile=f"b/{rel_path}",
                lineterm="",
            ),
            max_lines + 1,
        )
    )
    return lines[:max_lines], len(lines) > max_lines


def save_snapshot(
    rel_path: str,
    before: bytes | None,
    after: bytes | None,
    *,
    target: Path,
    context: dict[str, Any],
    pending: bool = False,
) -> dict[str, Any]:
    """Persist the pre-write content; returns metadata including ``snapshot_id``."""
    root = snapshot_root(target, context)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    snapshot_id = uuid.uuid4().hex
    meta = {
        "snapshot_id": snapshot_id,
        "path": rel_path,
        "existed": before is not None,
        "before_sha256": _sha256(before) if before is not None else "",
        "after_sha256": _sha256(after) if after is not None else None,
        "pending": pending,
        "created_at": datetime.now(UTC).isoformat(),
    }
    if before is not None and os.name == "posix":
        mode = stat.S_IMODE(target.stat().st_mode)
        if not _valid_mode(mode):
            raise SnapshotBudgetBlocked("snapshot_unsupported_permissions")
        meta.update(before_mode=mode, after_mode=mode if after is not None else None)
    encoded = json.dumps(meta, ensure_ascii=False).encode("utf-8")
    limits = _scope_limits(root)
    usage = {}
    if limits:
        usage = _snapshot_usage(root, limits, now=datetime.now(UTC))
        # A prepared patch replaces null with a hash and true with false at commit.
        reserved = 63 if pending else 0
        projected_bytes = usage["snapshot_bytes"] + len(encoded) + len(before or b"") + reserved
        if ("max_count" in limits and usage["snapshot_count"] + 1 > limits["max_count"]) or (
            "max_bytes" in limits and projected_bytes > limits["max_bytes"]
        ):
            raise SnapshotBudgetBlocked("snapshot_budget_exceeded", **usage)
    (root / f"{snapshot_id}.bak").write_bytes(before or b"")
    (root / f"{snapshot_id}.json").write_bytes(encoded)
    return {**meta, "_retention_usage": usage}


def read_snapshot(
    snapshot_id: str, *, target: Path, context: dict[str, Any]
) -> dict[str, Any] | None:
    if len(snapshot_id) != 32 or any(char not in "0123456789abcdef" for char in snapshot_id):
        return None
    root = snapshot_root(target, context)
    meta_path = root / f"{snapshot_id}.json"
    try:
        if (
            root.is_symlink()
            or root.parent.is_symlink()
            or not stat.S_ISREG(meta_path.lstat().st_mode)
        ):
            return None
        if meta_path.stat().st_size > 65536:
            return None
        data = json.loads(meta_path.read_bytes())
        created = _snapshot_created_at(data, snapshot_id)
    except (OSError, TypeError, ValueError, KeyError):
        return None
    data["snapshot_status"] = "pending" if data["pending"] else "retained"
    try:
        limits = _scope_limits(root)
    except SnapshotBudgetBlocked:
        return data
    if "max_age_seconds" in limits:
        data["retention_window_elapsed"] = (datetime.now(UTC) - created).total_seconds() > limits[
            "max_age_seconds"
        ]
    return data


def _restore_recorded_mode(
    target: Path, backup: bytes, current: bytes | None, before_mode: int, after_mode: int | None
) -> None:
    flags = os.O_RDWR | os.O_NOFOLLOW
    if current is None:
        flags |= os.O_CREAT | os.O_EXCL
    fd = os.open(target, flags, 0o600)
    with os.fdopen(fd, "r+b") as stream:
        observed = os.fstat(stream.fileno())
        if not stat.S_ISREG(observed.st_mode) or (
            current is not None
            and (stat.S_IMODE(observed.st_mode) != after_mode or stream.read() != current)
        ):
            raise OSError("file changed before restore")
        stream.seek(0)
        stream.write(backup)
        stream.truncate()
        stream.flush()
        if stat.S_IMODE(os.fstat(stream.fileno()).st_mode) != before_mode:
            os.fchmod(stream.fileno(), before_mode)
        stream.seek(0)
        if stream.read() != backup or stat.S_IMODE(os.fstat(stream.fileno()).st_mode) != before_mode:
            raise OSError("restored file did not match snapshot")


def restore_snapshot(snapshot_id: str, target: Path, *, context: dict[str, Any]) -> dict[str, Any]:
    """Restore ``target`` to the snapshot; fail closed when the file changed since."""
    meta = read_snapshot(snapshot_id, target=target, context=context)
    if meta is None or meta.get("pending"):
        return {"ok": False, "error": "快照不存在或已损坏"}
    try:
        current = target.read_bytes() if target.is_file() else None
        digest = _sha256(current) if current is not None else None
        if digest != meta.get("after_sha256"):
            return {"ok": False, "error": "文件在写入后又被修改，已拒绝撤销"}
        backup_path = snapshot_root(target, context) / f"{snapshot_id}.bak"
        if (
            not stat.S_ISREG(backup_path.lstat().st_mode)
            or backup_path.stat().st_size > _MAX_SNAPSHOT_BYTES
        ):
            return {"ok": False, "error": "快照原始内容已损坏，已拒绝撤销"}
        backup = backup_path.read_bytes()
        if meta["existed"]:
            if _sha256(backup) != meta["before_sha256"]:
                return {"ok": False, "error": "快照原始内容已损坏，已拒绝撤销"}
            if "before_mode" in meta:
                if os.name != "posix":
                    return {"ok": False, "error": "当前平台无法核验原文件权限"}
                _restore_recorded_mode(
                    target, backup, current, meta["before_mode"], meta["after_mode"]
                )
            else:
                if current is None and os.name == "posix":
                    return {"ok": False, "error": "历史快照缺少原文件权限，已拒绝重建"}
                target.write_bytes(backup)
        elif backup:
            return {"ok": False, "error": "快照原始内容已损坏，已拒绝撤销"}
        else:
            target.unlink(missing_ok=True)
    except OSError:
        logger.warning("Write snapshot restoration failed", exc_info=True)
        return {"ok": False, "error": "撤销失败，请检查文件权限或稍后重试"}
    return {
        "ok": True,
        "path": str(meta.get("path") or ""),
        "restored": True,
        "permission_status": "verified" if "before_mode" in meta else "unknown",
    }


def snapshot_payload(
    rel_path: str,
    before: bytes | None,
    after: bytes | None,
    *,
    target: Path,
    context: dict[str, Any],
    prepared: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Diff plus snapshot metadata for a single write, omitting oversized snapshots."""
    diff, truncated = build_unified_diff(
        rel_path,
        (before or b"").decode("utf-8", errors="replace"),
        (after or b"").decode("utf-8", errors="replace"),
    )
    if before is not None and len(before) > _MAX_SNAPSHOT_BYTES:
        if _scope_limits(snapshot_root(target, context)):
            raise SnapshotBudgetBlocked("snapshot_file_too_large")
        return {"diff": diff, "diff_truncated": truncated, "snapshot_skipped": "文件过大"}
    meta = prepared or save_snapshot(rel_path, before, after, target=target, context=context)
    usage = meta.pop("_retention_usage", {})
    if prepared:
        meta.update(after_sha256=_sha256(after) if after is not None else None, pending=False)
        if "before_mode" in meta:
            mode = stat.S_IMODE(target.stat().st_mode) if after is not None else None
            if mode is not None and not _valid_mode(mode):
                raise OSError("unsupported permissions after patch")
            meta["after_mode"] = mode
        (snapshot_root(target, context) / f"{meta['snapshot_id']}.json").write_text(
            json.dumps(meta, ensure_ascii=False), encoding="utf-8"
        )
    return {
        "diff": diff,
        "diff_truncated": truncated,
        "snapshot_id": meta["snapshot_id"],
        "snapshot_status": "retained",
        **({"prior_snapshot_usage": usage} if usage else {}),
    }
