"""Optional structured audit sink with an explicit persistence receipt."""

from __future__ import annotations

import json
import os
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.utils.logging.audit_sanitizer import sanitize_audit_record
from app.utils.process_lock import exclusive_file_lock


def audit_log_path() -> str:
    """Return the configured JSONL path; empty means this sink is disabled."""
    return (os.environ.get("AUDIT_LOG_PATH") or "").strip()


def append_audit_record(path: Path, record: dict[str, Any]) -> bool:
    """Append one complete sanitized record; confirm only after file fsync."""
    try:
        payload = sanitize_audit_record(record)
        payload.setdefault("ts", datetime.now(UTC).isoformat())
        encoded = (json.dumps(payload, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
        target = path.resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        with exclusive_file_lock(
            target.with_name(target.name + ".lock"),
            blocking=True,
            timeout=2,
            reject_symlink=True,
        ):
            flags = os.O_RDWR | os.O_APPEND | os.O_CREAT
            flags |= getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
            fd = os.open(target, flags, 0o600)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode):
                    return False
                # A torn previous append must not absorb the next valid record.
                if info.st_size:
                    os.lseek(fd, -1, os.SEEK_END)
                    if os.read(fd, 1) != b"\n":
                        return False
                if os.write(fd, encoded) != len(encoded):
                    return False
                os.fsync(fd)
            finally:
                os.close(fd)
    except (OSError, ValueError):
        return False
    return True


def append_audit_event(record: dict[str, Any]) -> bool:
    """Use the existing configured sink. Never replay an uncertain append."""
    path = audit_log_path()
    return bool(path) and append_audit_record(Path(path), record)
