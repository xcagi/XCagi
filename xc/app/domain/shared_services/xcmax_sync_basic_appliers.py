"""Personnel and department sync appliers."""

from __future__ import annotations

import logging
import sys
from typing import Any

logger = logging.getLogger(__name__)


def _facade() -> Any:
    return sys.modules["app.domain.shared_services.xcmax_sync_service"]


@_facade().register_entity_applier("personnel")
def _apply_personnel(item: dict[str, Any]) -> str | None:
    """人员变更：写入 taiyangniao-pro attendance_employees / products。"""
    payload = item.get("payload") or {}
    name = str(payload.get("name") or payload.get("employee_name") or "").strip()
    if not name:
        return "Missing personnel name"
    try:
        import sqlite3
        from datetime import datetime

        from app.mod_sdk.private_sqlite import resolve_mod_private_sqlite_path

        db_path = resolve_mod_private_sqlite_path("taiyangniao_pro.db")
        conn = sqlite3.connect(str(db_path))
        now = datetime.now().isoformat(timespec="seconds")
        dept = str(payload.get("department") or "").strip()
        conn.execute(
            "\n            INSERT OR IGNORE INTO attendance_employees\n                (source_file, employee_name, department, main_department,\n                 attendance_group, employee_no, position, user_id)\n            VALUES (?, ?, ?, ?, ?, ?, ?, ?)\n            ",
            (
                "xcmax_sync",
                name,
                dept,
                dept,
                payload.get("attendance_group") or "XCmax",
                payload.get("employee_no") or "",
                payload.get("position") or "",
                payload.get("user_id") or "",
            ),
        )
        conn.execute(
            "\n            INSERT INTO products (source_file, model_number, name, specification, price, unit, created_at, updated_at)\n            VALUES (?, ?, ?, ?, ?, ?, ?, ?)\n            ",
            (
                "xcmax_sync",
                payload.get("employee_id") or name,
                name,
                payload.get("position") or "",
                0.0,
                dept,
                now,
                now,
            ),
        )
        conn.commit()
        conn.close()
    except _facade().RECOVERABLE_ERRORS as exc:
        _facade().logger.warning("apply_personnel failed for %s: %s", name, exc)
        return type(exc).__name__


@_facade().register_entity_applier("department")
def _apply_department(item: dict[str, Any]) -> str | None:
    """部门变更：写入 attendance_departments / customers。"""
    payload = item.get("payload") or {}
    dept = str(payload.get("department") or payload.get("customer_name") or "").strip()
    if not dept:
        return "Missing department name"
    try:
        import sqlite3
        from datetime import datetime

        from app.mod_sdk.private_sqlite import resolve_mod_private_sqlite_path

        db_path = resolve_mod_private_sqlite_path("taiyangniao_pro.db")
        conn = sqlite3.connect(str(db_path))
        now = datetime.now().isoformat(timespec="seconds")
        conn.execute(
            "\n            INSERT OR IGNORE INTO attendance_departments\n                (source_file, department, main_department, attendance_group)\n            VALUES (?, ?, ?, ?)\n            ",
            ("xcmax_sync", dept, dept, payload.get("attendance_group") or "XCmax"),
        )
        conn.execute(
            "\n            INSERT INTO customers (source_file, customer_name, contact_person, contact_phone,\n                                   address, purchase_unit, created_at, updated_at)\n            VALUES (?, ?, ?, ?, ?, ?, ?, ?)\n            ",
            ("xcmax_sync", dept, "", "", "", "", now, now),
        )
        conn.commit()
        conn.close()
    except _facade().RECOVERABLE_ERRORS as exc:
        _facade().logger.warning("apply_department failed for %s: %s", dept, exc)
        return type(exc).__name__
