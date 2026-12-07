"""交付签收（SQLite 侧存储）。"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.domain.shared_services import user_cs_pipeline as pipelines


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _db_path() -> Path:
    root = pipelines._pipeline_roots()[0].parent / "user_cs_signoffs"
    return root / "signoffs.db"


@contextmanager
def _connect():
    conn = sqlite3.connect(str(_db_path()))
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def ensure_signoff_schema() -> None:
    _db_path().parent.mkdir(parents=True, exist_ok=True)
    with _connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS delivery_signoffs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                market_user_id INTEGER NOT NULL,
                username TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                signed_by TEXT,
                notes TEXT,
                payload_json TEXT,
                created_at TEXT NOT NULL,
                confirmed_at TEXT
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_delivery_signoff_customer_status "
            "ON delivery_signoffs (market_user_id, status, id)"
        )


def signoff_backend_info() -> dict[str, Any]:
    ensure_signoff_schema()
    return {
        "backend": "sqlite",
        "path": str(_db_path()),
        "note": "桌面本地签收库",
    }


def create_signoff_request(
    market_user_id: int,
    *,
    username: str = "",
    signed_by: str = "",
    notes: str = "",
) -> dict[str, Any]:
    ensure_signoff_schema()
    now = _now_iso()
    uid = int(market_user_id)

    def request(doc: dict[str, Any]) -> bool:
        fields = doc.get("contract_fields") or {}
        # Freeze the order explicitly linked to this delivery contract at issuance.
        order_ref = str(
            fields.get("expected_out_trade_no") or fields.get("out_trade_no") or ""
        ).strip()
        payload = json.dumps({"market_user_id": uid, "username": username, "order_ref": order_ref})
        with _connect() as conn:
            pending = conn.execute(
                """SELECT id, created_at FROM delivery_signoffs WHERE market_user_id = ? AND status = 'pending'
                   AND signed_by = ? AND notes = ? AND payload_json = ? ORDER BY id DESC LIMIT 1""",
                (uid, signed_by, notes, payload),
            ).fetchone()
            if pending:
                sid = pending["id"]
            else:
                cur = conn.execute(
                    """INSERT INTO delivery_signoffs
                       (market_user_id, username, status, signed_by, notes, payload_json, created_at)
                       VALUES (?, ?, 'pending', ?, ?, ?, ?)""",
                    (uid, username, signed_by, notes, payload, now),
                )
                sid = int(cur.lastrowid)
        doc["delivery_signoff"] = {
            "id": sid,
            "status": "pending",
            "order_ref": order_ref,
            "created_at": pending["created_at"] if pending else now,
        }
        return True

    saved, _ = pipelines.mutate_pipeline(uid, request, username=username)
    request_row = saved["delivery_signoff"]
    return {
        "signoff_id": request_row["id"],
        "status": "pending",
        "created_at": request_row["created_at"],
    }


def confirmed_delivery(doc: dict[str, Any], order_ref: str | None = None) -> dict[str, Any] | None:
    """Read the original customer-owned receipt; JSON only selects the record."""
    current = doc.get("delivery_signoff") or {}
    sid = current.get("id") or (doc.get("delivery") or {}).get("signoff_id")
    if not order_ref and (type(sid) is not int or sid <= 0):
        return None
    if not _db_path().is_file():
        return None
    with _connect() as conn:
        query = """SELECT id, confirmed_at, payload_json FROM delivery_signoffs
                   WHERE market_user_id = ? AND status = 'confirmed' AND confirmed_at IS NOT NULL"""
        if order_ref:
            # A subsequent request for another order must not hide a completed delivery.
            query += """ AND json_extract(CASE WHEN json_valid(payload_json) THEN payload_json END,
                                         '$.order_ref') = ? ORDER BY id DESC LIMIT 1"""
            row = conn.execute(query, (doc["market_user_id"], order_ref)).fetchone()
        else:
            row = conn.execute(query + " AND id = ?", (doc["market_user_id"], sid)).fetchone()
    if not row or not row["confirmed_at"]:
        return None
    try:
        payload = json.loads(row["payload_json"] or "{}")
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    return {
        "signoff_id": row["id"],
        "confirmed_at": row["confirmed_at"],
        "order_ref": payload.get("order_ref") or "",
    }


def confirm_signoff(
    signoff_id: int,
    *,
    market_user_id: int,
    username: str = "",
) -> dict[str, Any]:
    ensure_signoff_schema()
    sid, uid = int(signoff_id), int(market_user_id)
    with _connect() as conn:
        conn.execute(
            """UPDATE delivery_signoffs SET status = 'confirmed', confirmed_at = ?, username = ?
               WHERE id = ? AND market_user_id = ? AND status = 'pending'""",
            (_now_iso(), username, sid, uid),
        )
        row = conn.execute(
            """SELECT confirmed_at FROM delivery_signoffs
               WHERE id = ? AND market_user_id = ? AND status = 'confirmed'""",
            (sid, uid),
        ).fetchone()
        if not row or not row["confirmed_at"]:
            raise ValueError("签收记录不存在")
        confirmed_at = row["confirmed_at"]

    def project(doc: dict[str, Any]) -> bool:
        current = doc.get("delivery_signoff") or {}
        if current.get("id", sid) != sid:
            return False  # A later request owns the current customer workflow.
        doc["delivery_signoff"] = {**current, "id": sid, "status": "confirmed"}
        delivery = dict(doc.get("delivery") or {})
        delivery.update(signoff_id=sid, signoff_confirmed_at=confirmed_at)
        doc["delivery"] = delivery
        rec = doc.get("reconciliation") or {}
        ref = rec.get("order_ref")
        paid = bool(rec.get("status") == "reconciled" and ref and confirmed_delivery(doc, ref))
        pipelines.apply_pipeline_stage(doc, "reconciled" if paid else "delivered", "signoff", "")
        return True

    pipelines.mutate_pipeline(uid, project, username=username)
    return {"signoff_id": sid, "status": "confirmed", "confirmed_at": confirmed_at}
