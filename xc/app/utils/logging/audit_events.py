"""Optional structured audit sink with an explicit persistence receipt."""

from __future__ import annotations

import json
import os
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.utils.logging.audit_sanitizer import sanitize_audit_record


def audit_log_path() -> str:
    """Return the configured JSONL path; empty means this sink is disabled."""
    return (os.environ.get("AUDIT_LOG_PATH") or "").strip()


def append_audit_event(record: dict[str, Any]) -> bool:
    """Return True only after a complete, flushed append to the configured file.

    Disabled, failed and uncertain writes never grant a persistence receipt.
    Do not automatically replay an append whose outcome is uncertain.
    """
    path = audit_log_path()
    if not path:
        return False
    try:
        payload = sanitize_audit_record(record)
        payload.setdefault("ts", datetime.now(UTC).isoformat())
        encoded = (json.dumps(payload, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT
        flags |= getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(target, flags, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return False
            if os.write(fd, encoded) != len(encoded):
                return False
            os.fsync(fd)
        finally:
            os.close(fd)
    except (OSError, ValueError):
        return False
    return True
