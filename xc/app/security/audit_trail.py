"""Security audit trail append helper, using the common durable writer."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from app.utils.logging.audit_events import append_audit_record


def append_audit_event(path: Path, event: dict[str, Any]) -> None:
    if not append_audit_record(path, {"ts": time.time(), **event}):
        raise OSError("security audit persistence unconfirmed")
