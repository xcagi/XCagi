"""Verified personnel reads for protected natural-language chat actions."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import asdict
from typing import Any

from app.domain.app_pure.chat_business_safety_core import (
    _DB_NAME,
    BusinessActorIdentity,
    BusinessChatIntent,
    UnverifiedAttendanceOwner,
    _connect_existing,
    _extract_employee_no,
    _extract_person_name,
    _new_receipt,
    _not_executed,
    _payload,
    _resolve_person_from_actor,
    _row_scope,
    _table_exists,
)


def _handle_personnel_read(
    message: str, intent: BusinessChatIntent, *, actor: BusinessActorIdentity
) -> dict[str, Any]:
    conn = _connect_existing()
    source = f"{_DB_NAME}:attendance_employees"
    if conn is None:
        return _not_executed(
            intent,
            "人员查询未执行：本机尚无可核验的人员库。请先导入人员名单。",
            reason="personnel_database_missing",
            source=source,
            status="unavailable",
        )
    try:
        if not _table_exists(conn, "attendance_employees"):
            return _not_executed(
                intent,
                "人员查询未执行：人员库尚未初始化。请先导入人员名单。",
                reason="personnel_table_missing",
                source=source,
                status="unavailable",
            )
        employee_no = _extract_employee_no(message)
        person_name = _extract_person_name(message)
        # A number takes precedence over a name. NULL disables an unused filter;
        # an empty string from a resolved historical record is still an exact match.
        name_filter = None if employee_no else (person_name or None)
        number_filter = employee_no or None
        user_filter = number_filter
        if not employee_no and not person_name and re.search(r"我|本人", message):
            person = _resolve_person_from_actor(conn, actor)
            if person is None:
                return _not_executed(
                    intent,
                    "已尝试查询，但当前登录账号没有绑定人员档案。请先在人员管理中绑定账号，或提供姓名/工号。",
                    reason="current_user_not_mapped",
                    source=source,
                    details={"actor": asdict(actor)},
                )
            name_filter = str(person["employee_name"] or "")
            number_filter = str(person["employee_no"] or "")
            user_filter = str(person["user_id"] or "")
        scope, owner_values = _row_scope(conn, "attendance_employees", actor)
        matched = (
            " FROM attendance_employees WHERE (? IS NULL OR TRIM(employee_name) = ?) "
            "AND (? IS NULL OR TRIM(employee_no) = ? OR TRIM(user_id) = ?) AND " + scope
        )
        params = [name_filter, name_filter, number_filter, number_filter, user_filter, *owner_values]
        rows = conn.execute(
            "SELECT employee_name, employee_no, department, position, user_id"
            + matched + " ORDER BY employee_name, id LIMIT 50",
            params,
        ).fetchall()
        total = int(conn.execute("SELECT COUNT(*)" + matched, params).fetchone()[0] or 0)
    except UnverifiedAttendanceOwner:
        return _not_executed(
            intent,
            "人员查询未执行：无法确认当前账号的人员数据归属。",
            reason="personnel_owner_unverified",
            source=source,
            status="unavailable",
        )
    except sqlite3.Error as exc:
        return _not_executed(
            intent,
            "人员查询未执行：读取人员库失败。",
            reason=f"personnel_query_failed:{exc}",
            source=source,
            status="failed",
        )
    finally:
        conn.close()

    receipt = _new_receipt(
        intent,
        status="verified" if rows else "verified_empty",
        executed=True,
        verified=True,
        source=source,
        affected_rows=len(rows),
        details={"matched_total": total, "employee_no": employee_no, "employee_name": person_name},
    )
    if not rows:
        key = employee_no or person_name or "当前登录账号"
        return _payload(
            f"已查询真实人员库，但没有找到“{key}”对应的员工；本次没有猜测姓名或部门。",
            intent,
            receipt,
        )
    lines = ["已查询真实人员库："]
    for row in rows[:20]:
        lines.append(
            f"- {str(row['employee_name'] or '未命名')}｜工号 {str(row['employee_no'] or '未设置')}｜"
            f"{str(row['department'] or '未设置部门')}｜{str(row['position'] or '未设置岗位')}"
        )
    if total > len(rows):
        lines.append(f"另有 {total - len(rows)} 条匹配记录未展开。")
    lines.append(f"数据来源：{source}；查询回执：{receipt['receipt_id']}。")
    return _payload("\n".join(lines), intent, receipt)
