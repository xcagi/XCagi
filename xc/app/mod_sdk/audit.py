"""
Mod SDK 审计工具 — 提供统一的审计写入接口给各 Mod blueprint。

Mod 在执行写操作（删除客户/产品、导出数据等）前调用 ``write_audit_event``，
审计记录落入主库 ``ai_action_audit`` 表，与审批模块共享同一张轨迹表。

用法示例（在 Mod blueprint.py 中）::

    from app.mod_sdk.audit import write_audit_event

    @bp.route('/customers/<int:cid>', methods=['DELETE'])
    def delete_customer(cid):
        write_audit_event(
            actor=request.headers.get('X-User-ID'),
            action='mod_customer_delete',
            payload={'customer_id': cid, 'mod_id': current_app.config.get('MOD_ID')},
        )
        ...
"""

from __future__ import annotations

import logging
from typing import Any

from app.utils.logging.audit_sanitizer import sanitize_audit_record
from app.utils.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)


def write_audit_event(
    actor: int | str | None,
    action: str,
    payload: dict[str, Any] | None = None,
) -> bool:
    """Return True only after the existing database transaction commits.

    Audit failure is distinct from the outcome of the original business action.
    """
    import hashlib
    import json

    from sqlalchemy.exc import DBAPIError

    try:
        actor_id: int | None = None
        if actor is not None:
            try:
                actor_id = int(str(actor).strip())
            except (TypeError, ValueError):
                actor_id = None

        from sqlalchemy import text

        from app.db.session import get_db

        body = sanitize_audit_record(payload or {})
        encoded = json.dumps(body, ensure_ascii=False, allow_nan=False)
        if len(encoded) > 4096:
            compact = {
                "_audit_truncated": True,
                "payload_sha256": hashlib.sha256(encoded.encode()).hexdigest(),
            }
            for key in (
                "tenant_id", "actor_id", "task_id", "run_id", "life_id", "mod_id",
                "approval_id", "event_id", "trace_id", "conversation_id", "customer_id",
                "draft_id", "customer_message_id", "reply_message_id", "source_draft_id",
                "status", "outcome", "error_code",
            ):
                if key in body:
                    candidate = {**compact, key: body[key]}
                    if len(json.dumps(candidate, ensure_ascii=False)) <= 4096:
                        compact = candidate
            encoded = json.dumps(compact, ensure_ascii=False)
        with get_db() as db:
            statement = (
                "INSERT INTO ai_action_audit (actor, action, payload) "
                "VALUES (:actor, :action, CAST(:payload AS jsonb))"
                if db.get_bind().dialect.name == "postgresql"
                else "INSERT INTO ai_action_audit (actor, action, payload) "
                "VALUES (:actor, :action, :payload)"
            )
            db.execute(
                text(statement),
                {
                    "actor": actor_id,
                    "action": str(action or "").strip()[:200],
                    "payload": encoded,
                },
            )
    except (DBAPIError,) + RECOVERABLE_ERRORS as exc:
        logger.warning("Mod audit persistence unconfirmed: %s", type(exc).__name__)
        return False
    return True
