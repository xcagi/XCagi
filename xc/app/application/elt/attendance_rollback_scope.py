"""Evidence for conservative single-run attendance rollback on a shared source.

Legacy tables lack row ownership. Refuse rollback when another source batch or
unattributed rows existed, or when any source row changed after this run committed.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

# Complete static statements: identifiers cannot be supplied by a caller.
SOURCE_QUERIES = {
    "attendance_import_batches": "SELECT * FROM attendance_import_batches WHERE source_file = ? ORDER BY id",
    "attendance_daily_records": "SELECT * FROM attendance_daily_records WHERE source_file = ? ORDER BY id",
    "attendance_monthly_marks": "SELECT * FROM attendance_monthly_marks WHERE source_file = ? ORDER BY id",
    "attendance_employees": "SELECT * FROM attendance_employees WHERE source_file = ? ORDER BY id",
    "attendance_departments": "SELECT * FROM attendance_departments WHERE source_file = ? ORDER BY id",
    "products": "SELECT * FROM products WHERE source_file = ? ORDER BY id",
    "customers": "SELECT * FROM customers WHERE source_file = ? ORDER BY id",
}


def source_snapshot(conn: sqlite3.Connection, source_file: str) -> tuple[str, bool]:
    snapshot = {}
    any_rows = False
    for table, query in SOURCE_QUERIES.items():
        rows = conn.execute(query, (source_file,)).fetchall()
        snapshot[table] = [list(row) for row in rows]
        any_rows = any_rows or bool(rows)
    encoded = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest(), any_rows


def has_external_reference(conn: sqlite3.Connection, source_file: str) -> bool:
    """Shared names/department identities are ambiguous in legacy tables: refuse."""
    found = conn.execute(
        "SELECT 1 FROM attendance_employees own JOIN ("
        "SELECT employee_name, source_file FROM attendance_employees UNION ALL "
        "SELECT employee_name, source_file FROM attendance_daily_records UNION ALL "
        "SELECT employee_name, source_file FROM attendance_monthly_marks"
        ") other ON own.employee_name = other.employee_name "
        "WHERE own.source_file = ? AND other.source_file != ? LIMIT 1",
        (source_file, source_file),
    ).fetchone()
    if found:
        return True
    found = conn.execute(
        "SELECT 1 FROM attendance_departments own JOIN ("
        "SELECT department, source_file FROM attendance_departments UNION ALL "
        "SELECT department, source_file FROM attendance_employees UNION ALL "
        "SELECT department, source_file FROM attendance_daily_records"
        ") other ON own.department = other.department "
        "WHERE own.source_file = ? AND own.department != '' AND other.source_file != ? LIMIT 1",
        (source_file, source_file),
    ).fetchone()
    return found is not None


def verified_replay_ids(db, path: Path, context: dict, source_file: str) -> set[str]:
    """Return only records still covered by a completed run of this owner and tenant."""
    from app.application.elt.service_support import load_json
    from app.db.models.elt import EltRun

    if not context.get("owner_user_id") or not context.get("tenant_id") or not path.is_file():
        return set()
    candidates = db.query(EltRun.id, EltRun.receipt_json).filter(
        EltRun.tenant_id == context["tenant_id"],
        EltRun.owner_user_id == context["owner_user_id"],
        EltRun.target_type == "attendance",
        EltRun.file_sha256 == context["file_sha256"],
        EltRun.status == "completed",
        EltRun.rollback_status.is_(None),
    )
    receipts = set()
    for run_id, raw in candidates:
        receipt = load_json(raw, {})
        scope = receipt.get("rollback_scope") if isinstance(receipt, dict) else None
        if (
            isinstance(scope, dict)
            and type(scope.get("version")) is int
            and scope["version"] == 1
            and scope.get("run_id") == run_id
            and scope.get("source_file") == source_file
            and scope.get("exclusive_source") is True
            and type(receipt.get("batch_id")) is int
            and receipt.get("source_file") == source_file
            and receipt.get("db_path") == str(path)
            and isinstance(scope.get("digest"), str)
        ):
            receipts.add((receipt["batch_id"], scope["digest"]))
    if not receipts:
        return set()
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            conn.execute("BEGIN")
            batches = conn.execute(
                "SELECT id FROM attendance_import_batches WHERE source_file=?", (source_file,)
            ).fetchmany(2)
            if len(batches) != 1:
                return set()
            digest, _ = source_snapshot(conn, source_file)
            if (batches[0][0], digest) not in receipts:
                return set()
            return {
                row[0]
                for row in conn.execute(
                    "SELECT business_id FROM attendance_daily_records WHERE source_file=? "
                    "UNION SELECT business_id FROM attendance_monthly_marks WHERE source_file=?",
                    (source_file, source_file),
                )
                if row[0]
            }
    except sqlite3.Error:
        return set()
