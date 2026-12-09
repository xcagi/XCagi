"""Tenant-owned warehouse work orders. ERP movements are immutable source snapshots."""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing, contextmanager
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from fastapi import HTTPException


@contextmanager
def database(path: Path, *, write: bool = False):
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY,
                movement_id INTEGER NOT NULL UNIQUE,
                kind TEXT NOT NULL,
                source TEXT NOT NULL,
                expected_quantity TEXT NOT NULL,
                completed_quantity TEXT,
                shortage_quantity TEXT,
                wave TEXT NOT NULL,
                assignee TEXT NOT NULL,
                status TEXT NOT NULL,
                version INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS tasks_status ON tasks(status, id);
            CREATE INDEX IF NOT EXISTS tasks_wave ON tasks(wave, id);
            CREATE TABLE IF NOT EXISTS task_events (
                task_id INTEGER NOT NULL REFERENCES tasks(id),
                version INTEGER NOT NULL,
                action TEXT NOT NULL,
                status TEXT NOT NULL,
                params TEXT NOT NULL,
                actor_id INTEGER NOT NULL,
                actor_name TEXT NOT NULL,
                at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                PRIMARY KEY(task_id, version)
            );
            CREATE TABLE IF NOT EXISTS creation_requests (
                request_id TEXT PRIMARY KEY,
                task_id INTEGER NOT NULL REFERENCES tasks(id)
            );
        """)
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db


def _text(value, label, limit=200):
    if not isinstance(value, str) or not 0 < len(value.strip()) <= limit:
        raise HTTPException(422, f"{label}必须为 1 至 {limit} 字的文本")
    return value.strip()


def _quantity(value):
    # Same exact precision as ERP Numeric(18,4). No floating point arithmetic.
    raw = str(value)
    if not re.fullmatch(r"[0-9]{1,14}(?:\.[0-9]{1,4})?", raw):
        raise HTTPException(422, "数量须为非负数，整数最多 14 位、小数最多 4 位")
    return format(Decimal(raw).normalize(), "f")


def _request_key(value):
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, "请求编号需要有效的 UUID") from exc


def _json(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def _event(db, task_id, version, action, status, params, actor):
    db.execute(
        "INSERT INTO task_events(task_id,version,action,status,params,actor_id,actor_name) "
        "VALUES (?,?,?,?,?,?,?)",
        (task_id, version, action, status, _json(params), *actor),
    )


# A task returned from discrepancy rework has already had physical execution reported.
_TASK_SELECT = """
    SELECT tasks.*, (status='assigned' AND NOT EXISTS (
        SELECT 1 FROM task_events e WHERE e.task_id=tasks.id AND e.action='report'
    )) AS can_cancel FROM tasks
"""


def _summary(row):
    item = dict(row)
    item["source"] = json.loads(item["source"])
    item["can_cancel"] = bool(item["can_cancel"])
    return item


def receipt(db, task_id):
    row = db.execute(_TASK_SELECT + " WHERE id=?", (task_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "找不到仓储作业单")
    result = _summary(row)
    result["history"] = [
        {**dict(event), "params": json.loads(event["params"])}
        for event in db.execute(
            "SELECT version,action,status,params,actor_id,actor_name,at FROM task_events "
            "WHERE task_id=? ORDER BY version",
            (task_id,),
        )
    ]
    return result


def list_page(db, status, page, per_page, *, wave=None):
    where, params = [], []
    if status:
        where.append("status=?")
        params.append(status)
    if wave:
        where.append("wave=?")
        params.append(wave)
    clause = " WHERE " + " AND ".join(where) if where else ""
    total = db.execute("SELECT count(*) FROM tasks" + clause, params).fetchone()[0]
    rows = db.execute(
        _TASK_SELECT + clause + " ORDER BY id DESC LIMIT ? OFFSET ?",
        (*params, per_page, (page - 1) * per_page),
    )
    return {
        "data": [_summary(row) for row in rows],
        "total": total,
        "page": page,
        "per_page": per_page,
    }


def task_ids_for_sources(db, movement_ids):
    ids = list(dict.fromkeys(movement_ids))
    if not ids:
        return {}
    if len(ids) > 100:
        raise ValueError("ERP source pages support up to 100 movements")
    placeholders = ",".join("?" for _ in ids)
    rows = db.execute(
        f"SELECT movement_id,id FROM tasks WHERE movement_id IN ({placeholders})", ids
    )
    return {row["movement_id"]: row["id"] for row in rows}


def _check_original(task, movement_id, wave, assignee, actor):
    dispatched = task["history"][0]
    if (
        task["movement_id"] != movement_id
        or dispatched["actor_id"] != actor[0]
        or dispatched["params"] != {"wave": wave, "assignee": assignee}
    ):
        raise HTTPException(409, "请求编号或库存流水已用于其他派工内容")
    return task


def find_request(db, request_id, movement_id, wave, assignee, actor):
    row = db.execute(
        "SELECT task_id FROM creation_requests WHERE request_id=?", (_request_key(request_id),)
    ).fetchone()
    if row is None:
        return None
    return _check_original(
        receipt(db, row["task_id"]),
        movement_id,
        _text(wave, "波次"),
        _text(assignee, "作业人"),
        actor,
    )


def create(db, source, actor, *, wave, assignee, request_id):
    wave, assignee = _text(wave, "波次"), _text(assignee, "作业人")
    request_key = _request_key(request_id)
    movement_id = source["id"]
    if type(movement_id) is not int or movement_id < 1 or source["kind"] not in ("pick", "putaway"):
        raise HTTPException(422, "库存流水无法用于仓储派工")
    expected = _quantity(source["quantity"])
    if expected == "0":
        raise HTTPException(422, "库存流水数量须大于零")
    task = find_request(db, request_key, movement_id, wave, assignee, actor)
    if task is not None:
        return task
    previous = db.execute("SELECT id FROM tasks WHERE movement_id=?", (movement_id,)).fetchone()
    if previous:
        task_id = previous["id"]
        _check_original(receipt(db, task_id), movement_id, wave, assignee, actor)
    else:
        cursor = db.execute(
            "INSERT INTO tasks(movement_id,kind,source,expected_quantity,wave,assignee,status,version) "
            "VALUES (?,?,?,?,?,?,'assigned',1)",
            (movement_id, source["kind"], _json(source), expected, wave, assignee),
        )
        task_id = cursor.lastrowid
        _event(db, task_id, 1, "dispatch", "assigned", {"wave": wave, "assignee": assignee}, actor)
    db.execute(
        "INSERT INTO creation_requests(request_id,task_id) VALUES (?,?)", (request_key, task_id)
    )
    return receipt(db, task_id)


# Required fields are also the replay fingerprint. A surplus field must never silently
# disappear (for example a handover receipt submitted with a cancellation).
_ACTIONS = {
    "report": ("assigned", ("completed_quantity",)),
    "rework": ("exception", ("reason",)),
    "close": ("reported", ("handover_ref",)),
    "accept_shortage": ("exception", ("reason", "handover_ref")),
    "cancel": ("assigned", ("reason",)),
    "reissue": ("cancelled", ("reason", "wave", "assignee")),
}
_NEXT = {
    "rework": "assigned",
    "close": "closed",
    "accept_shortage": "closed",
    "cancel": "cancelled",
    "reissue": "assigned",
}
_LABELS = {"wave": "波次", "assignee": "作业人", "handover_ref": "交接凭证号", "reason": "原因"}


def _action_params(action, body, expected):
    required = set(_ACTIONS[action][1])
    given = {
        key
        for key, value in body.items()
        if key not in {"expected_version", "action"} and value is not None
    }
    if action == "report" and "reason" in given:
        required.add("reason")
    if given != required:
        raise HTTPException(422, "作业操作的字段缺失或不适用")
    params = {
        key: _text(body[key], _LABELS[key], 1000 if key == "reason" else 200)
        for key in required
        if key in _LABELS
    }
    if action == "report":
        params["completed_quantity"] = _quantity(body["completed_quantity"])
        quantity = Decimal(params["completed_quantity"])
        if quantity > expected:
            raise HTTPException(422, "实作量不能超过原单数量")
        if quantity < expected and not params.get("reason"):
            raise HTTPException(422, "短少必须登记差异原因")
    return params


def transition(db, task_id, body, actor):
    current = receipt(db, task_id)
    action, expected_version = body.get("action"), body.get("expected_version")
    if action not in _ACTIONS or type(expected_version) is not int or expected_version < 1:
        raise HTTPException(422, "操作或版本无效")
    expected = Decimal(current["expected_quantity"])
    params = _action_params(action, body, expected)
    version = expected_version + 1
    if current["version"] != expected_version:
        event = next((e for e in current["history"] if e["version"] == version), None)
        if (
            event
            and event["actor_id"] == actor[0]
            and event["action"] == action
            and event["params"] == params
        ):
            return current
        raise HTTPException(409, "作业单已更新，请刷新后重新操作")
    if current["status"] != _ACTIONS[action][0] or (
        action == "cancel" and not current["can_cancel"]
    ):
        raise HTTPException(409, "当前作业状态不允许此操作")

    completed, shortage = current["completed_quantity"], current["shortage_quantity"]
    if action == "report":
        completed = params["completed_quantity"]
        shortage = format((expected - Decimal(completed)).normalize(), "f")
        status = "reported" if shortage == "0" else "exception"
    else:
        status = _NEXT[action]
        if action == "rework":
            completed = shortage = None
    changed = db.execute(
        "UPDATE tasks SET status=?,version=?,completed_quantity=?,shortage_quantity=?,wave=?,assignee=? "
        "WHERE id=? AND version=?",
        (
            status,
            version,
            completed,
            shortage,
            params.get("wave", current["wave"]),
            params.get("assignee", current["assignee"]),
            task_id,
            expected_version,
        ),
    )
    if changed.rowcount != 1:
        raise HTTPException(409, "作业单已更新，请刷新后重新操作")
    _event(db, task_id, version, action, status, params, actor)
    return receipt(db, task_id)
