"""The waybill's event log owns dispatch, transit and proof of delivery."""

import sqlite3
from contextlib import closing, contextmanager

from fastapi import HTTPException

TRANSITIONS = {
    "dispatch": ({"planned"}, "dispatched"),
    "cancel": ({"planned", "dispatched"}, "cancelled"),
    "depart": ({"dispatched"}, "in_transit"),
    "exception": ({"in_transit"}, "exception"),
    "resolve": ({"exception"}, "in_transit"),
    "sign": ({"in_transit"}, "signed"),
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS waybills (
    id INTEGER PRIMARY KEY,
    waybill_no TEXT NOT NULL UNIQUE,
    origin TEXT NOT NULL,
    destination TEXT NOT NULL,
    cargo TEXT NOT NULL,
    source_ref TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS waybill_events (
    waybill_id INTEGER NOT NULL REFERENCES waybills(id),
    version INTEGER NOT NULL,
    action TEXT NOT NULL,
    status TEXT NOT NULL,
    actor_id INTEGER NOT NULL,
    actor_name TEXT NOT NULL,
    at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    note TEXT NOT NULL DEFAULT '',
    carrier TEXT NOT NULL DEFAULT '',
    vehicle TEXT NOT NULL DEFAULT '',
    recipient TEXT NOT NULL DEFAULT '',
    proof_ref TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (waybill_id, version)
);
CREATE UNIQUE INDEX IF NOT EXISTS waybill_one_dispatch
    ON waybill_events(waybill_id) WHERE action = 'dispatch';
"""

# State and POD come from the last event. Allocation remains available after departure.
_SUMMARY = """
SELECT w.*, last.status, last.version, last.at AS updated_at,
       coalesce(allocation.carrier,'') AS carrier, coalesce(allocation.vehicle,'') AS vehicle,
       last.recipient, last.proof_ref
FROM waybills AS w JOIN waybill_events AS last ON last.waybill_id=w.id
 AND last.version=(SELECT max(version) FROM waybill_events WHERE waybill_id=w.id)
LEFT JOIN waybill_events AS allocation ON allocation.waybill_id=w.id AND allocation.action='dispatch'
"""


@contextmanager
def database(path, *, write=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.executescript(_SCHEMA)
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db


def detail(db, waybill_id):
    row = db.execute(_SUMMARY + " WHERE w.id=?", (waybill_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "找不到运单")
    history = db.execute(
        """SELECT version,action,status,actor_id,actor_name,at,note,carrier,vehicle,recipient,proof_ref
           FROM waybill_events WHERE waybill_id=? ORDER BY version""",
        (waybill_id,),
    )
    return {**row, "history": [dict(event) for event in history]}


def list_page(db, status, q, page, per_page):
    clauses = []
    params = []
    if status:
        clauses.append("last.status=?")
        params.append(status)
    if q.strip():
        columns = (
            "w.waybill_no",
            "w.origin",
            "w.destination",
            "w.cargo",
            "w.source_ref",
            "allocation.carrier",
            "allocation.vehicle",
        )
        clauses.append(
            "(" + " OR ".join(f"instr(lower({column}),lower(?))>0" for column in columns) + ")"
        )
        params.extend([q.strip()] * len(columns))
    query = _SUMMARY + (" WHERE " + " AND ".join(clauses) if clauses else "")
    total = db.execute("SELECT count(*) FROM (" + query + ")", params).fetchone()[0]
    rows = db.execute(
        query + " ORDER BY w.id DESC LIMIT ? OFFSET ?",
        (*params, per_page, (page - 1) * per_page),
    )
    return {"data": [dict(row) for row in rows], "total": total, "page": page, "per_page": per_page}


def create(db, body, actor):
    previous = db.execute(
        "SELECT * FROM waybills WHERE waybill_no=?", (body.waybill_no,)
    ).fetchone()
    if previous:
        if any(previous[k] != value for k, value in body.model_dump().items()):
            raise HTTPException(409, "运单号已用于其他运输委托")
        return detail(db, previous["id"])
    waybill_id = db.execute(
        """INSERT INTO waybills (waybill_no,origin,destination,cargo,source_ref)
           VALUES (:waybill_no,:origin,:destination,:cargo,:source_ref)""",
        body.model_dump(),
    ).lastrowid
    db.execute(
        """INSERT INTO waybill_events (waybill_id,version,action,status,actor_id,actor_name)
           VALUES (?,1,'create','planned',?,?)""",
        (waybill_id, *actor),
    )
    return detail(db, waybill_id)


def transition(db, waybill_id, body, actor):
    current = detail(db, waybill_id)
    fields = body.model_dump(exclude={"expected_version"})
    if body.expected_version != current["version"]:
        # When the first response was lost, the original actor may replay only its exact event.
        index = body.expected_version
        if index < len(current["history"]):
            event = current["history"][index]
            if event["actor_id"] == actor[0] and all(event[k] == v for k, v in fields.items()):
                return current
        raise HTTPException(409, "运单已更新，请刷新后重试")
    required, status = TRANSITIONS[body.action]
    if current["status"] not in required:
        raise HTTPException(409, "运单当前状态不允许此操作")
    db.execute(
        """INSERT INTO waybill_events
           (waybill_id,version,action,status,actor_id,actor_name,note,carrier,vehicle,recipient,proof_ref)
           VALUES (:waybill_id,:version,:action,:status,:actor_id,:actor_name,:note,:carrier,
                   :vehicle,:recipient,:proof_ref)""",
        {
            **fields,
            "waybill_id": waybill_id,
            "version": body.expected_version + 1,
            "status": status,
            "actor_id": actor[0],
            "actor_name": actor[1],
        },
    )
    return detail(db, waybill_id)
