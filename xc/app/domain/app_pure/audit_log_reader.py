"""Read the configured JSONL audit source without presenting gaps as empty history."""

from __future__ import annotations

import csv
import io
import json
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.utils.excel.excel_utils import neutralize_spreadsheet_formula
from app.utils.logging.audit_events import audit_log_path


class AuditSourceUnavailable(RuntimeError):
    """The selected audit source cannot provide a complete export."""


def _scan_records(visit: Callable[[dict[str, Any]], None]) -> str:
    path = audit_log_path()
    if not path:
        return "not_configured"
    incomplete = False
    try:
        target = Path(path)
        if not stat.S_ISREG(target.stat().st_mode):
            return "unavailable"
        with target.open("rb") as fh:
            for line in fh:
                if not line.endswith(b"\n"):
                    incomplete = True
                    continue
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                    if not isinstance(obj, dict):
                        incomplete = True
                        continue
                    visit(obj)
                except (ValueError, UnicodeError, RecursionError):
                    incomplete = True
    except FileNotFoundError:
        return "not_found"
    except OSError:
        return "unavailable"
    return "partial" if incomplete else "ready"


def _load_records() -> tuple[list[dict[str, Any]], str]:
    records: list[dict[str, Any]] = []
    status = _scan_records(records.append)
    if status not in {"ready", "partial"}:
        return [], status
    records.reverse()
    return records, status


def list_audit_log_entries(*, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    records, source_status = _load_records()
    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))
    return {
        "items": records[offset : offset + limit],
        "total": len(records),
        "path_configured": source_status != "not_configured",
        "source_status": source_status,
    }


def read_audit_receipt(audit_id: int) -> dict[str, Any] | None:
    """Resolve a receipt only if the complete source identifies exactly one row."""
    found = None
    ambiguous = False

    def match(row: dict[str, Any]) -> None:
        nonlocal found, ambiguous
        stored_id = row.get("audit_id")
        if type(stored_id) is int and stored_id == audit_id:
            if found is not None:
                ambiguous = True
            found = row

    status = _scan_records(match)
    if status != "ready":
        raise AuditSourceUnavailable(status)
    if ambiguous:
        raise AuditSourceUnavailable("ambiguous_receipt")
    return found


def export_audit_log_csv(*, limit: int = 500) -> str:
    """Export only from a readable, complete source."""
    records, source_status = _load_records()
    if source_status != "ready":
        raise AuditSourceUnavailable(source_status)
    records = records[: max(1, min(int(limit), 2000))]
    if not records:
        return "action,timestamp,success,user_id,ip\n"

    fieldnames = list(dict.fromkeys(key for row in records for key in row))
    reserved = set(fieldnames)
    headers = []
    for key in fieldnames:
        header = neutralize_spreadsheet_formula(key)
        if header != key:
            # Keep original literal column names distinct after escaping.
            while header in reserved:
                header = "'" + header
            reserved.add(header)
        headers.append(header)

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    for row in records:
        writer.writerow(neutralize_spreadsheet_formula(row.get(key, "")) for key in fieldnames)
    return buf.getvalue()
