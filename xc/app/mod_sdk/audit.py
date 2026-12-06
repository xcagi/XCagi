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

    from sqlalchemy.exc import DBAPIError

    try:
        actor_id: int | None = None
        if actor is not None:
            try:
                actor_id = int(str(actor).strip())
            except (TypeError, ValueError):
                actor_id = None

        from app.db.session import get_db
        from app.domain.shared_services.ai_action_audit_service import write_ai_action

        with get_db() as db:
            write_ai_action(db, actor_id, action, payload)
    except (DBAPIError,) + RECOVERABLE_ERRORS as exc:
        logger.warning("Mod audit persistence unconfirmed: %s", type(exc).__name__)
        return False
    return True
