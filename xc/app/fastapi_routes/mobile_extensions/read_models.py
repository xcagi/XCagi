"""MobileReadModels: explicit collaborators for one mobile capability."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from app.application.mobile_extensions.protocols import (
    DatabaseCall,
)
from app.utils.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class MobileReadModelsPorts:
    database: DatabaseCall


class MobileReadModels:
    def __init__(self, ports: MobileReadModelsPorts) -> None:
        self.ports = ports

        def _approval_items(user: object, limit: int = 100) -> list[dict[str, Any]]:
            from app.application.approval_workspace.access import (
                can_review_workflow,
                is_workflow_request,
                node_has_reviewer,
            )
            from app.db.models.approval import ApprovalRequest, ApprovalStatus

            tenant = getattr(user, "tenant_id", None)
            uid = getattr(user, "id", None)
            if type(tenant) is not int or tenant <= 0 or type(uid) is not int or uid <= 0:
                return []
            from app.infrastructure.tenant_scope import owned_tenant_scope

            with owned_tenant_scope(tenant), ports.database() as db:
                query = (
                    db.query(ApprovalRequest)
                    .filter(ApprovalRequest.tenant_id == tenant)
                    .order_by(ApprovalRequest.created_at.desc())
                )
                result = []
                for row in query.yield_per(100):
                    active = row.status in (
                        ApprovalStatus.PENDING.value,
                        ApprovalStatus.IN_PROGRESS.value,
                    )
                    if row.applicant_id != uid and not (
                        active
                        and (
                            node_has_reviewer(row.current_node, uid)
                            or (
                                row.current_node is None
                                and is_workflow_request(row)
                                and can_review_workflow(db, row, uid)
                            )
                        )
                    ):
                        continue
                    result.append(
                        {
                            "id": row.id,
                            "title": row.title,
                            "status": row.status,
                            "request_no": row.request_no,
                        }
                    )
                    if len(result) >= limit:
                        break
                return result

        self._approval_items = _approval_items

        def _shipment_items(user: object, limit: int = 100) -> list[dict[str, Any]]:
            from app.application.auth_app_service import get_auth_app_service
            from app.db.models.shipment import ShipmentRecord
            from app.db.models.user import User
            from app.db.session import get_host_db

            tenant = getattr(user, "tenant_id", None)
            uid = getattr(user, "id", None)
            if type(tenant) is not int or tenant <= 0 or type(uid) is not int or uid <= 0:
                return []
            with get_host_db() as host:
                actor = host.get(User, uid)
                if actor is None or not actor.is_active or actor.tenant_id != tenant:
                    return []
                if not get_auth_app_service().has_permission(actor, "shipment.view"):
                    return []
            from app.infrastructure.tenant_scope import owned_tenant_scope

            with owned_tenant_scope(tenant), ports.database() as db:
                rows = (
                    db.query(ShipmentRecord)
                    .filter(ShipmentRecord.tenant_id == tenant)
                    .order_by(ShipmentRecord.id.desc())
                    .limit(limit)
                    .all()
                )
                return [
                    {
                        "id": r.id,
                        "order_number": getattr(r, "order_number", None)
                        or getattr(r, "shipment_no", None),
                        "status": r.status,
                    }
                    for r in rows
                ]

        self._shipment_items = _shipment_items

        def _ai_conversation_changes(user: object, limit: int = 100) -> list[dict[str, Any]]:
            """查询当前用户最近的 AI 对话消息，供移动端增量同步。"""
            uid = int(getattr(user, "id", 0) or 0)
            if uid <= 0:
                return []
            try:
                from app.db.models.ai import AIConversation, AIConversationSession
                from app.domain.conversation.message_visibility import public_messages

                with ports.database() as db:
                    rows = (
                        db.query(AIConversation)
                        .join(
                            AIConversationSession,
                            AIConversation.session_id == AIConversationSession.session_id,
                        )
                        .filter(
                            # The session owns the transcript; legacy message owner
                            # fields cannot grant or revoke access to that session.
                            AIConversationSession.user_id == uid,
                            AIConversationSession.deleted_at.is_(None),
                            public_messages(db),
                        )
                        .order_by(AIConversation.id.desc())
                        .limit(limit)
                        .all()
                    )
                    return [
                        {
                            "id": r.id,
                            "session_id": r.session_id,
                            "role": r.role,
                            "content": r.content,
                            "intent": r.intent or "",
                            "created_at": r.created_at.isoformat() if r.created_at else "",
                        }
                        for r in reversed(rows)
                    ]
            except RECOVERABLE_ERRORS as exc:
                logger.warning("ai_conversation_changes: %s", exc)
                return []

        self._ai_conversation_changes = _ai_conversation_changes
