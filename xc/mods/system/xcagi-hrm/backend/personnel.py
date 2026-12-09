"""HRM projections and human-confirmed changes against the attendance master."""

import hashlib
import json
from datetime import UTC, datetime

from fastapi import HTTPException

# A change outside HRM also invalidates a revision when any of the underlying facts change.
_EMPLOYEES = """
    SELECT e.id,e.employee_no,e.employee_name,e.department,e.position,
           e.main_department,e.attendance_group,e.user_id,e.hrm_departed_at,
           (SELECT MAX(c.id) FROM hrm_changes c
            WHERE c.owner_user_id=e.owner_user_id AND c.employee_id=e.id) AS last_change
    FROM attendance_employees e WHERE e.owner_user_id=?
"""
_FIELDS = ("id", "employee_no", "employee_name", "department", "position")


def _digest(value):
    encoded = json.dumps(value, separators=(",", ":"), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def _employee(row):
    record = {key: row[key] for key in _FIELDS}
    record["status"] = "departed" if row["hrm_departed_at"] else "active"
    record["revision"] = _digest(dict(row))
    return record


def _find(conn, owner, employee_id):
    row = conn.execute(_EMPLOYEES + " AND e.id=?", (owner, employee_id)).fetchone()
    if row is None:
        raise HTTPException(404, "人员档案不存在")
    return _employee(row)


_DEPARTMENTS = """
    WITH names AS (
        SELECT department FROM attendance_departments WHERE owner_user_id=?
        UNION SELECT department FROM attendance_employees
              WHERE owner_user_id=? AND hrm_departed_at IS NULL
    )
    SELECT names.department, COUNT(e.id) AS employee_count FROM names
    LEFT JOIN attendance_employees e
        ON e.department=names.department AND e.owner_user_id=? AND e.hrm_departed_at IS NULL
    WHERE trim(names.department)<>'' GROUP BY names.department
"""


def list_departments(conn, owner):
    return {
        "items": [
            dict(row)
            for row in conn.execute(_DEPARTMENTS + " ORDER BY names.department", (owner,) * 3)
        ]
    }


def summary(conn, owner):
    row = conn.execute(
        "SELECT COUNT(*) FILTER (WHERE hrm_departed_at IS NULL) AS active, "
        "COUNT(hrm_departed_at) AS departed FROM attendance_employees WHERE owner_user_id=?",
        (owner,),
    ).fetchone()
    count = conn.execute("SELECT COUNT(*) FROM (" + _DEPARTMENTS + ")", (owner,) * 3).fetchone()[0]
    return {**dict(row), "departments": count}


def list_employees(conn, owner, q, status, page, page_size):
    conditions = {
        "all": "",
        "active": " AND e.hrm_departed_at IS NULL",
        "departed": " AND e.hrm_departed_at IS NOT NULL",
    }
    query = _EMPLOYEES + conditions[status]
    params = [owner]
    if q.strip():
        query += (
            " AND ("
            + " OR ".join(f"instr(lower(e.{field}),lower(?))>0" for field in _FIELDS[1:])
            + ")"
        )
        params.extend([q.strip()] * (len(_FIELDS) - 1))
    total = conn.execute("SELECT COUNT(*) FROM (" + query + ")", params).fetchone()[0]
    rows = conn.execute(
        query + " ORDER BY e.id LIMIT ? OFFSET ?", [*params, page_size, (page - 1) * page_size]
    )
    return {
        "items": [_employee(row) for row in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


def history(conn, owner, employee_id):
    _find(conn, owner, employee_id)
    rows = conn.execute(
        "SELECT action,occurred_at,actor,reason,before_json,after_json FROM hrm_changes "
        "WHERE owner_user_id=? AND employee_id=? ORDER BY id DESC",
        (owner, employee_id),
    )
    return {
        "items": [
            {
                **json.loads(row["after_json"]),
                **{key: row[key] for key in ("action", "occurred_at", "actor", "reason")},
                "before": json.loads(row["before_json"]) if row["before_json"] else None,
            }
            for row in rows
        ]
    }


def _department(conn, owner, name):
    rows = conn.execute(
        "SELECT DISTINCT main_department FROM attendance_departments "
        "WHERE owner_user_id=? AND department=?",
        (owner, name),
    ).fetchall()
    if len(rows) > 1:
        raise HTTPException(409, "存在同名部门，请先在考勤部门管理核对上级部门")
    if rows:
        return rows[0][0] or name
    conn.execute(
        "INSERT INTO attendance_departments (source_file,department,main_department,attendance_group,owner_user_id) "
        "VALUES ('manual',?,?, '',?)",
        (name, name, owner),
    )
    return name


def _onboard(conn, actor, facts):
    if conn.execute(
        "SELECT 1 FROM attendance_employees WHERE owner_user_id=? "
        "AND (employee_no=? OR (employee_name=? AND department=?))",
        (actor.owner, facts["employee_no"], facts["employee_name"], facts["department"]),
    ).fetchone():
        raise HTTPException(409, "同一工号或同部门同名人员已有档案")
    parent = _department(conn, actor.owner, facts["department"])
    return conn.execute(
        "INSERT INTO attendance_employees "
        "(source_file,employee_name,employee_no,department,position,main_department,attendance_group,user_id,owner_user_id) "
        "VALUES (?,?,?,?,?,?,'','',?)",
        (
            f"hrm-{actor.user_id}",
            facts["employee_name"],
            facts["employee_no"],
            facts["department"],
            facts["position"],
            parent,
            actor.owner,
        ),
    ).lastrowid


def _transfer(conn, owner, person, facts):
    if (person["department"], person["position"]) == (facts["department"], facts["position"]):
        raise HTTPException(409, "部门和岗位均未发生变化")
    if conn.execute(
        "SELECT 1 FROM attendance_employees WHERE owner_user_id=? "
        "AND employee_name=? AND department=? AND id<>? AND hrm_departed_at IS NULL",
        (owner, person["employee_name"], facts["department"], person["id"]),
    ).fetchone():
        raise HTTPException(409, "目标部门存在同名人员，请先核对档案")
    if person["department"] != facts["department"]:
        parent = _department(conn, owner, facts["department"])
        conn.execute(
            "UPDATE attendance_employees SET department=?, main_department=?, position=? "
            "WHERE id=? AND owner_user_id=?",
            (facts["department"], parent, facts["position"], person["id"], owner),
        )
    else:
        conn.execute(
            "UPDATE attendance_employees SET position=? WHERE id=? AND owner_user_id=?",
            (facts["position"], person["id"], owner),
        )


def change(conn, actor, action, employee_id, facts):
    owner = actor.owner
    request_id = facts["request_id"]
    digest = _digest([action, employee_id, facts])
    prior = conn.execute(
        "SELECT payload_digest,after_json FROM hrm_changes WHERE owner_user_id=? AND request_id=?",
        (owner, request_id),
    ).fetchone()
    if prior:
        if prior["payload_digest"] != digest:
            raise HTTPException(409, "该操作编号已用于其他变更")
        return json.loads(prior["after_json"])

    occurred_at = datetime.now(UTC).isoformat(timespec="microseconds")
    before = None
    if action == "onboard":
        employee_id = _onboard(conn, actor, facts)
    else:
        before = _find(conn, owner, employee_id)
        if before["revision"] != facts["revision"]:
            raise HTTPException(409, "人员档案已变化，请刷新后核对")
        if before["status"] != "active":
            raise HTTPException(409, "已离职档案不可办理此变更")
        if action == "transfer":
            _transfer(conn, owner, before, facts)
        elif action == "offboard":
            conn.execute(
                "UPDATE attendance_employees SET hrm_departed_at=? WHERE id=? AND owner_user_id=?",
                (occurred_at, employee_id, owner),
            )
        else:
            raise ValueError("unknown HRM change")
    event_id = conn.execute(
        "INSERT INTO hrm_changes "
        "(owner_user_id,employee_id,actor_id,actor,action,reason,occurred_at,request_id,payload_digest,before_json,after_json) "
        "VALUES (?,?,?,?,?,?,?,?,?,?, '{}')",
        (
            owner,
            employee_id,
            actor.user_id,
            owner,
            action,
            facts["reason"],
            occurred_at,
            request_id,
            digest,
            json.dumps(before, ensure_ascii=False) if before else None,
        ),
    ).lastrowid
    after = _find(conn, owner, employee_id)
    conn.execute(
        "UPDATE hrm_changes SET after_json=? WHERE id=?",
        (json.dumps(after, ensure_ascii=False), event_id),
    )
    return after
