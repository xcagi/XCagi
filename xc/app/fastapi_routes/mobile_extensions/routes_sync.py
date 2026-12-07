"""SyncRoutes: explicit collaborators for one mobile capability."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from app.application.mobile_extensions.protocols import (
    AiConversationChangesCall,
    ApprovalItemsCall,
    ListPostsCall,
    MobilePrincipal,
    MobileSyncRuntimeContractCall,
    ShipmentItemsCall,
    SyncDatabaseCall,
    UserDependency,
)
from app.fastapi_routes.mobile_extensions.models import (
    SyncAckBody,
    SyncPullBody,
    SyncPushBody,
)
from app.utils.device_system.mobile_api import format_mobile_response
from app.utils.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SyncRoutesPorts:
    list_posts: ListPostsCall
    mobile_sync_runtime_contract: MobileSyncRuntimeContractCall
    sync_database: SyncDatabaseCall
    ai_conversation_changes: AiConversationChangesCall
    approval_items: ApprovalItemsCall
    shipment_items: ShipmentItemsCall


class SyncRoutes:
    def __init__(self, ports: SyncRoutesPorts, get_user: UserDependency) -> None:
        self.ports = ports
        self.router = router = APIRouter()

        def _mobile_sync_runtime_contract() -> dict[str, Any]:
            # Enterprise life runtime policy, not a claim about the transport,
            # device connectivity, or independent official cloud services.
            return {
                "source": "host",
                "sync_mode": "host",
                "runtime_scope": "enterprise_life",
                "standalone_supported": False,
                "desktop_required": True,
                "executor_required": True,
                "mobile_flow_parity": False,
                "offline_cache_supported": True,
                "desktop_executor": {
                    "required": True,
                    "role": "primary_runtime",
                    "required_for": [
                        "life_runtime",
                        "business_execution",
                        "local_files",
                        "local_cli",
                        "local_printing",
                        "lan_devices",
                    ],
                },
            }

        self._mobile_sync_runtime_contract = _mobile_sync_runtime_contract

        def reader(user):
            from app.db.models.user import User
            from app.db.session import get_host_db

            denied = JSONResponse(
                format_mobile_response(None, "账号身份尚未绑定", success=False, code=403),
                status_code=403,
            )
            uid = getattr(user, "id", None)
            if type(uid) is not int or uid <= 0:
                return denied
            tenant = getattr(user, "tenant_id", None)
            if tenant is not None and (type(tenant) is not int or tenant <= 0):
                return denied
            try:
                with get_host_db() as session:
                    actor = session.get(User, uid)
                    if actor is None or not actor.is_active or actor.tenant_id != tenant:
                        return denied
            except RECOVERABLE_ERRORS:
                return unavailable()
            return (uid, tenant)

        def unavailable():
            return JSONResponse(
                format_mobile_response(None, "同步服务暂不可用", success=False, code=503),
                status_code=503,
            )

        @router.get("/sync/status", response_model=None)
        async def mobile_sync_status(user: MobilePrincipal | None = Depends(get_user)) -> object:
            if user is None:
                return JSONResponse(
                    format_mobile_response(None, "未授权", success=False, code=401), status_code=401
                )
            scope = reader(user)
            if isinstance(scope, JSONResponse):
                return scope
            from app.domain.shared_services.xcmax_sync_service import mobile_im_events

            try:
                db = ports.sync_database()
                state = db.mobile_progress(*scope)
                _, count = mobile_im_events(db, *scope, since=None, count_only=True)
                st = {
                    "healthy": True,
                    "local_cursor": state["delivered"],
                    "remote_cursor": state["acked"],
                    "last_sync_at": state["last_sync_at"],
                    "outbox_count": 0,
                    "inbox_pending": 0,
                    "conflict_count": count,
                }
            except RECOVERABLE_ERRORS:
                return unavailable()
            st.update(ports.mobile_sync_runtime_contract())
            return format_mobile_response(data=st)

        self.mobile_sync_status = mobile_sync_status

        @router.post("/sync/pull", response_model=None)
        async def mobile_sync_pull(
            body: SyncPullBody, user: MobilePrincipal | None = Depends(get_user)
        ) -> object:
            if user is None:
                return JSONResponse(
                    format_mobile_response(None, "未授权", success=False, code=401), status_code=401
                )
            scope = reader(user)
            if isinstance(scope, JSONResponse):
                return scope
            from app.domain.shared_services.xcmax_sync_service import mobile_im_events

            try:
                sync_db = ports.sync_database()
                state = sync_db.mobile_progress(*scope)
                # Old clients persisted the node-wide cursor. Replay from the last actually offered page.
                since = min(body.since_cursor, state["delivered"])
                changes, cursor = mobile_im_events(sync_db, *scope, since=since)
                ai_changes = ports.ai_conversation_changes(user, limit=100)
                circle_posts = ports.list_posts(user_id=scope[0], limit=50, owned_only=True)
                approvals = ports.approval_items(user)
                shipments = ports.shipment_items(user)
                sync_db.mobile_progress(*scope, delivered=cursor)
                return format_mobile_response(
                    data={
                        **ports.mobile_sync_runtime_contract(),
                        "cursor": cursor,
                        "cursor_scope": "account",
                        "changes": changes,
                        "im_changes": changes,
                        "im_change_count": len(changes),
                        "ai_changes": ai_changes,
                        "ai_change_count": len(ai_changes),
                        "circle_posts": circle_posts,
                        "circle_post_count": len(circle_posts),
                        "approvals": approvals,
                        "shipments": shipments,
                    },
                )
            except RECOVERABLE_ERRORS as exc:
                logger.warning("mobile_sync_pull: %s", exc)
                return unavailable()

        self.mobile_sync_pull = mobile_sync_pull

        @router.post("/sync/push", response_model=None)
        async def mobile_sync_push(
            body: SyncPushBody, user: MobilePrincipal | None = Depends(get_user)
        ) -> object:
            if user is None:
                return JSONResponse(
                    format_mobile_response(None, "未授权", success=False, code=401), status_code=401
                )
            if body.items:
                return JSONResponse(
                    format_mobile_response(
                        None, "请通过对应业务接口提交并授权变更", success=False, code=403
                    ),
                    status_code=403,
                )
            scope = reader(user)
            if isinstance(scope, JSONResponse):
                return scope
            return format_mobile_response(data={"written": 0, "apply": {}})

        self.mobile_sync_push = mobile_sync_push

        @router.post("/sync/ack", response_model=None)
        async def mobile_sync_ack(
            body: SyncAckBody, user: MobilePrincipal | None = Depends(get_user)
        ) -> object:
            if user is None:
                return JSONResponse(
                    format_mobile_response(None, "未授权", success=False, code=401), status_code=401
                )
            scope = reader(user)
            if isinstance(scope, JSONResponse):
                return scope
            try:
                state = ports.sync_database().mobile_progress(*scope, ack=body.cursor)
                return format_mobile_response(data={"acked": state["acked"]})
            except ValueError:
                return JSONResponse(
                    format_mobile_response(None, "游标尚未交付给当前账号", success=False, code=409),
                    status_code=409,
                )
            except RECOVERABLE_ERRORS:
                return unavailable()

        self.mobile_sync_ack = mobile_sync_ack

        @router.get("/sync/conflicts", response_model=None)
        async def mobile_sync_conflicts(user: MobilePrincipal | None = Depends(get_user)) -> object:
            if user is None:
                return JSONResponse(
                    format_mobile_response(None, "未授权", success=False, code=401), status_code=401
                )
            scope = reader(user)
            if isinstance(scope, JSONResponse):
                return scope
            from app.domain.shared_services.xcmax_sync_service import mobile_im_events

            try:
                items, total = mobile_im_events(ports.sync_database(), *scope, since=None)
            except RECOVERABLE_ERRORS:
                return unavailable()
            return format_mobile_response(
                data={"items": items, "total": total, "truncated": total > len(items)}
            )

        self.mobile_sync_conflicts = mobile_sync_conflicts
