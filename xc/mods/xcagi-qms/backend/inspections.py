"""Tenant-owned inspection plans, sample decisions and nonconformance histories."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager

from fastapi import HTTPException

SCHEMA = """
    CREATE TABLE IF NOT EXISTS inspections (
        id INTEGER PRIMARY KEY,
        stage TEXT NOT NULL,
        batch_no TEXT NOT NULL,
        product TEXT NOT NULL,
        standard TEXT NOT NULL,
        lot_size INTEGER NOT NULL,
        sample_size INTEGER NOT NULL,
        accept_limit INTEGER NOT NULL,
        defective_qty INTEGER,
        ncr_no TEXT UNIQUE,
        disposition TEXT,
        status TEXT NOT NULL,
        version INTEGER NOT NULL
    );
    CREATE INDEX IF NOT EXISTS inspections_status ON inspections(status, id);
    CREATE TABLE IF NOT EXISTS inspection_events (
        inspection_id INTEGER NOT NULL REFERENCES inspections(id),
        version INTEGER NOT NULL,
        request_id TEXT NOT NULL UNIQUE,
        action TEXT NOT NULL,
        details TEXT NOT NULL,
        status TEXT NOT NULL,
        actor_id INTEGER NOT NULL,
        actor_name TEXT NOT NULL,
        at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
        PRIMARY KEY (inspection_id, version)
    );
"""

REQUIRED_STATE = {
    "inspect": "pending",
    "contain": "nonconforming",
    "correct": "contained",
    "verify": "awaiting_verification",
}


@contextmanager
def database(path, *, write=False):
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.executescript(SCHEMA)
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db


def list_page(db, status, q, page, per_page):
    conditions = []
    params = []
    if status:
        conditions.append("status = ?")
        params.append(status)
    if q:
        conditions.append(
            "(instr(lower(batch_no), lower(?)) > 0 OR instr(lower(product), lower(?)) > 0 "
            "OR instr(lower(ncr_no), lower(?)) > 0)"
        )
        params.extend((q, q, q))
    where = (" WHERE " + " AND ".join(conditions)) if conditions else ""
    total = db.execute("SELECT count(*) FROM inspections" + where, params).fetchone()[0]
    rows = db.execute(
        "SELECT * FROM inspections" + where + " ORDER BY id DESC LIMIT ? OFFSET ?",
        (*params, per_page, (page - 1) * per_page),
    )
    return {"data": [dict(row) for row in rows], "total": total, "page": page, "per_page": per_page}


def _inspection(db, inspection_id):
    row = db.execute("SELECT * FROM inspections WHERE id=?", (inspection_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "找不到检验单")
    return row


def receipt(db, inspection_id):
    record = dict(_inspection(db, inspection_id))
    events = db.execute(
        "SELECT version,action,details,status,actor_id,actor_name,at FROM inspection_events "
        "WHERE inspection_id=? ORDER BY version",
        (inspection_id,),
    )
    record["history"] = [
        {**dict(event), "details": json.loads(event["details"])} for event in events
    ]
    return record


def _prior_receipt(db, request_id, inspection_id, action, details, actor_id):
    event = db.execute(
        "SELECT inspection_id,action,details,actor_id FROM inspection_events WHERE request_id=?",
        (request_id,),
    ).fetchone()
    if event is None:
        return None
    if (
        event["action"] != action
        or event["actor_id"] != actor_id
        or event["details"] != details
        or (inspection_id is not None and event["inspection_id"] != inspection_id)
    ):
        raise HTTPException(409, "该提交编号已用于其他操作")
    return receipt(db, event["inspection_id"])


def _event(db, inspection_id, version, request_id, action, details, status, actor):
    db.execute(
        "INSERT INTO inspection_events "
        "(inspection_id,version,request_id,action,details,status,actor_id,actor_name) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (inspection_id, version, request_id, action, details, status, *actor),
    )


def _details(body):
    return json.dumps(
        body.model_dump(exclude={"request_id", "action"}, exclude_unset=True),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def create(db, body, actor):
    request_id = str(body.request_id)
    details = _details(body)
    previous = _prior_receipt(db, request_id, None, "create", details, actor[0])
    if previous is not None:
        return previous
    result = db.execute(
        "INSERT INTO inspections (stage,batch_no,product,standard,lot_size,sample_size,"
        "accept_limit,status,version) VALUES (?,?,?,?,?,?,?,'pending',1)",
        (
            body.stage,
            body.batch_no,
            body.product,
            body.standard,
            body.lot_size,
            body.sample_size,
            body.accept_limit,
        ),
    )
    inspection_id = result.lastrowid
    _event(db, inspection_id, 1, request_id, "create", details, "pending", actor)
    return receipt(db, inspection_id)


def transition(db, inspection_id, body, actor):
    current = _inspection(db, inspection_id)
    request_id = str(body.request_id)
    details = _details(body)
    action = body.action
    previous = _prior_receipt(db, request_id, inspection_id, action, details, actor[0])
    if previous is not None:
        return previous
    if current["version"] != body.expected_version:
        raise HTTPException(409, "检验单已更新，请刷新后再提交")
    if current["status"] != REQUIRED_STATE[action]:
        raise HTTPException(409, "当前检验状态不允许此操作")
    defective_qty = current["defective_qty"]
    ncr_no = current["ncr_no"]
    disposition = current["disposition"]
    if action == "inspect":
        defective_qty = body.defective_qty
        if defective_qty > current["sample_size"]:
            raise HTTPException(422, "不合格品数不能超过本单抽样数")
        if defective_qty <= current["accept_limit"]:
            status = "accepted"
        else:
            status = "nonconforming"
            ncr_no = f"NCR-{inspection_id:06d}"
    elif action == "contain":
        status = "contained"
    elif action == "correct":
        status = "awaiting_verification"
    else:
        status = "closed" if body.effective else "contained"
        disposition = body.disposition

    version = current["version"] + 1
    db.execute(
        "UPDATE inspections SET status=?,defective_qty=?,ncr_no=?,disposition=?,version=? WHERE id=?",
        (status, defective_qty, ncr_no, disposition, version, inspection_id),
    )
    _event(db, inspection_id, version, request_id, action, details, status, actor)
    return receipt(db, inspection_id)
