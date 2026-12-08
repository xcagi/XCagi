"""
AI 操作审计表（轻量 DDL）。启动时由 fastapi_app 调用 ensure_ai_action_audit_table。
"""

from __future__ import annotations

import hashlib
import json
import logging

from sqlalchemy import text

from app.db import engine
from app.utils.logging.audit_sanitizer import sanitize_audit_record

logger = logging.getLogger(__name__)


def _approval_number_sql(dialect_name: str) -> str:
    if dialect_name == "postgresql":
        return "(payload ->> 'request_no')"
    return "json_extract(CASE WHEN json_valid(payload) THEN payload END, '$.request_no')"


def ensure_ai_action_audit_table(bind=None) -> None:
    """若不存在则创建 ai_action_audit 表（PostgreSQL / SQLite）。"""
    bind = bind if bind is not None else engine
    postgres = bind.dialect.name == "postgresql"
    if postgres:
        ddl = """
        CREATE TABLE IF NOT EXISTS ai_action_audit (
            id BIGSERIAL PRIMARY KEY,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            actor TEXT,
            action TEXT NOT NULL,
            payload JSONB
        );
        """
    else:
        ddl = """
        CREATE TABLE IF NOT EXISTS ai_action_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            actor TEXT,
            action TEXT NOT NULL,
            payload TEXT
        );
        """
    if postgres:
        index = text(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_ai_action_approval_submission "
            "ON ai_action_audit (actor, (payload ->> 'request_no')) WHERE action='approval.submit'"
        )
    else:
        index = text(
            "CREATE INDEX IF NOT EXISTS ix_ai_action_approval_submission "
            "ON ai_action_audit (actor, json_extract(CASE WHEN json_valid(payload) THEN payload END, "
            "'$.request_no')) WHERE action='approval.submit'"
        )
    with bind.begin() as conn:
        conn.execute(text(ddl))
        if not postgres:
            conn.execute(index)
    if postgres:
        # Permit audit writes throughout the first build on existing installations.
        with bind.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(index)
    logger.info("ai_action_audit 表已就绪")


def has_approval_submission(db, actor: int, request_no: str) -> bool:
    """The original submit audit survives applicant-owned physical cleanup."""
    number = _approval_number_sql(db.get_bind().dialect.name)
    return (
        db.scalar(
            text(
                "SELECT 1 FROM ai_action_audit WHERE action='approval.submit' "
                f"AND actor=:actor AND {number}=:request_no LIMIT 1"
            ),
            {"actor": str(actor), "request_no": request_no},
        )
        is not None
    )


def _clean_payload(payload):
    body = sanitize_audit_record(payload or {})
    encoded = json.dumps(body, ensure_ascii=False, allow_nan=False)
    if len(encoded) <= 4096:
        return encoded
    compact = {
        "_audit_truncated": True,
        "payload_sha256": hashlib.sha256(encoded.encode()).hexdigest(),
    }
    for key in (
        "tenant_id",
        "actor_id",
        "task_id",
        "run_id",
        "life_id",
        "mod_id",
        "approval_id",
        "event_id",
        "trace_id",
        "conversation_id",
        "customer_id",
        "draft_id",
        "customer_message_id",
        "reply_message_id",
        "source_draft_id",
        "status",
        "outcome",
        "error_code",
        "source_event_id",
        "approval_request_id",
        "request_no",
        "business_id",
        "plan_id",
        "node_id",
    ):
        if key in body:
            candidate = {**compact, key: body[key]}
            if len(json.dumps(candidate, ensure_ascii=False)) <= 4096:
                compact = candidate
    return json.dumps(compact, ensure_ascii=False)


def write_ai_action(db, actor, action, payload, *, return_id=False):
    """Append in the caller's transaction; only its commit makes the returned ID durable."""
    if db.get_bind().dialect.name == "postgresql":
        command = (
            "INSERT INTO ai_action_audit (actor, action, payload) "
            "VALUES (:actor, :action, CAST(:payload AS jsonb))"
        )
    else:
        command = "INSERT INTO ai_action_audit (actor, action, payload) VALUES (:actor, :action, :payload)"
    result = db.execute(
        text(command + (" RETURNING id" if return_id else "")),
        {
            "actor": actor,
            "action": str(action or "").strip()[:200],
            "payload": _clean_payload(payload),
        },
    )
    if return_id:
        row_id = result.scalar_one()
        if type(row_id) is not int or row_id <= 0:
            raise ValueError("AI audit source returned an invalid row ID")
        return f"ai_action_audit:{row_id}"
    return None


def read_ai_action(db, audit_id):
    """Read by exact source and DB-generated primary key, never by payload correlation."""
    if not isinstance(audit_id, str) or not audit_id.startswith("ai_action_audit:"):
        return None
    number = audit_id.removeprefix("ai_action_audit:")
    if not number.isascii() or not number.isdecimal() or len(number) > 19:
        return None
    row_id = int(number)
    if not 0 < row_id < 2**63 or number != str(row_id):
        return None
    row = (
        db.execute(
            text("SELECT id,created_at,actor,action,payload FROM ai_action_audit WHERE id=:id"),
            {"id": row_id},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        return None
    payload = json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
    if not isinstance(payload, dict):
        raise ValueError("AI audit source returned an unreadable payload")
    return sanitize_audit_record(
        {
            "audit_id": audit_id,
            "source": "ai_action_audit",
            "created_at": str(row["created_at"]),
            "actor": row["actor"],
            "action": row["action"],
            "payload": payload,
        }
    )
