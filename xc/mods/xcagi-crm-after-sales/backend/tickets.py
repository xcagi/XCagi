"""Tenant-owned CRM customer cases and an immutable transition history."""

from __future__ import annotations

import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from fastapi import HTTPException

NEXT_STATES = {
    "open": {"processing"},
    "processing": {"resolved"},
    "resolved": {"processing", "closed"},
    "closed": set(),
}


@contextmanager
def database(path: Path, *, write: bool = False):
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS tickets (
                id INTEGER PRIMARY KEY,
                request_id TEXT NOT NULL UNIQUE,
                customer_id INTEGER NOT NULL,
                customer_name TEXT NOT NULL,
                subject TEXT NOT NULL,
                description TEXT NOT NULL,
                priority TEXT NOT NULL,
                status TEXT NOT NULL,
                version INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ticket_events (
                ticket_id INTEGER NOT NULL REFERENCES tickets(id),
                version INTEGER NOT NULL,
                status TEXT NOT NULL,
                note TEXT NOT NULL,
                satisfaction TEXT,
                actor_id INTEGER NOT NULL,
                actor_name TEXT NOT NULL,
                at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                PRIMARY KEY (ticket_id, version)
            );
        """)
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db


def receipt(db, ticket_id):
    row = db.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "找不到工单")
    result = dict(row)
    result.pop("request_id")
    result["history"] = [
        dict(event)
        for event in db.execute(
            "SELECT version,status,note,satisfaction,actor_id,actor_name,at FROM ticket_events "
            "WHERE ticket_id = ? ORDER BY version",
            (ticket_id,),
        )
    ]
    return result


def event(db, ticket_id, version, status, note, actor, satisfaction=None):
    db.execute(
        "INSERT INTO ticket_events (ticket_id,version,status,note,satisfaction,actor_id,actor_name) "
        "VALUES (?,?,?,?,?,?,?)",
        (ticket_id, version, status, note, satisfaction, *actor),
    )


def create(db, body, customer_name, actor):
    values = (body.customer_id, body.subject, body.description, body.priority)
    previous = db.execute(
        "SELECT id, customer_id, subject, description, priority FROM tickets WHERE request_id = ?",
        (str(body.request_id),),
    ).fetchone()
    if previous is not None:
        if tuple(previous)[1:] != values:
            raise HTTPException(409, "该提交编号已用于其他工单内容")
        return receipt(db, previous["id"])
    cursor = db.execute(
        "INSERT INTO tickets (request_id,customer_id,subject,description,priority,customer_name,"
        "status,version) VALUES (?,?,?,?,?,?,'open',1)",
        (str(body.request_id), *values, customer_name),
    )
    ticket_id = cursor.lastrowid
    event(db, ticket_id, 1, "open", body.description, actor)
    return receipt(db, ticket_id)


def transition(db, ticket_id, body, actor):
    current = receipt(db, ticket_id)
    version = body.expected_version + 1
    if body.expected_version != current["version"]:
        # An acknowledgement may have been lost after committing the event.
        repeated = any(
            item["version"] == version
            and item["actor_id"] == actor[0]
            and item["status"] == body.status
            and item["note"] == body.note
            and item["satisfaction"] == body.satisfaction
            for item in current["history"]
        )
        if repeated:
            return current
        raise HTTPException(409, "工单已更新，请刷新后重新操作")
    if body.satisfaction and current["status"] != "resolved":
        raise HTTPException(422, "满意度应在客户回访时登记")
    if body.status not in NEXT_STATES[current["status"]]:
        raise HTTPException(409, "当前状态不允许此操作")
    db.execute(
        "UPDATE tickets SET status=?,version=? WHERE id=?", (body.status, version, ticket_id)
    )
    event(db, ticket_id, version, body.status, body.note, actor, body.satisfaction)
    return receipt(db, ticket_id)


def list_page(db, status, page, per_page):
    parameters = (status,) if status else ()
    where = " WHERE status = ?" if status else ""
    total = db.execute("SELECT count(*) FROM tickets" + where, parameters).fetchone()[0]
    rows = db.execute(
        "SELECT id,customer_id,customer_name,subject,priority,status,version FROM tickets"
        + where
        + " ORDER BY id DESC LIMIT ? OFFSET ?",
        (*parameters, per_page, (page - 1) * per_page),
    )
    return {"data": [dict(row) for row in rows], "total": total, "page": page, "per_page": per_page}
