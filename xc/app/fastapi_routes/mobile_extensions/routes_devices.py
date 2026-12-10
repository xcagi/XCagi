"""DeviceRoutes: explicit collaborators for one mobile capability."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, cast

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy import Table

from app.application.mobile_extensions.protocols import (
    DatabaseCall,
    EnsureMobileDeviceTableCall,
    EnsureOutboxTableCall,
    MobilePrincipal,
    NowCall,
    UserDependency,
)
from app.domain.shared_services.mobile_push_binding import normalize_push_provider
from app.fastapi_routes.mobile_extensions.models import (
    DeviceRegisterBody,
)
from app.utils.device_system.mobile_api import format_mobile_response
from app.utils.operational_errors import RECOVERABLE_ERRORS


class DeviceTokenRecord(Protocol):
    """Writable instance values of the legacy Column-declared device model."""

    device_label: str
    platform: str
    fcm_token: str
    push_provider: str
    push_token: str
    product_sku: str
    updated_at: datetime


@dataclass(frozen=True)
class DeviceRoutesPorts:
    database: DatabaseCall
    warning: Callable[[str, Exception], None]
    ensure_mobile_device_table: EnsureMobileDeviceTableCall
    now: NowCall
    ensure_outbox_table: EnsureOutboxTableCall
    host_database: DatabaseCall | None = None


class DeviceRoutes:
    def __init__(self, ports: DeviceRoutesPorts, get_user: UserDependency) -> None:
        self.ports = ports
        self.router = router = APIRouter()

        def _ensure_mobile_device_table() -> None:
            try:
                from sqlalchemy import inspect

                from app.db.models.mobile_device import MobileDeviceToken

                with ports.database() as db:
                    bind = db.get_bind()
                    insp = inspect(bind)
                    if not insp.has_table(MobileDeviceToken.__tablename__):
                        cast("Table", MobileDeviceToken.__table__).create(bind, checkfirst=True)
            except RECOVERABLE_ERRORS as exc:
                ports.warning("mobile_device_tokens ensure: %s", exc)

        self._ensure_mobile_device_table = _ensure_mobile_device_table

        def _ensure_outbox_table() -> None:
            try:
                from sqlalchemy import inspect

                from app.db.models.mobile_notification import MobileNotificationOutbox

                with ports.database() as db:
                    bind = db.get_bind()
                    insp = inspect(bind)
                    if not insp.has_table(MobileNotificationOutbox.__tablename__):
                        cast("Table", MobileNotificationOutbox.__table__).create(
                            bind, checkfirst=True
                        )
            except RECOVERABLE_ERRORS as exc:
                ports.warning("mobile_notification_outbox ensure: %s", exc)

        self._ensure_outbox_table = _ensure_outbox_table

        @router.post("/devices/register", response_model=None)
        async def mobile_device_register(
            body: DeviceRegisterBody,
            request: Request = None,
            user: MobilePrincipal | None = Depends(get_user),
        ) -> object:
            if user is None:
                return JSONResponse(
                    format_mobile_response(None, "未授权", success=False, code=401),
                    status_code=401,
                )
            ports.ensure_mobile_device_table()
            from app.db.models.mobile_device import MobileDeviceToken

            token = (body.push_token or body.fcm_token).strip()
            provider = normalize_push_provider(body.push_provider)
            if not token:
                return JSONResponse(
                    format_mobile_response(None, "缺少 push_token", success=False, code=400),
                    status_code=400,
                )
            if body.installation_proof or body.binding_sequence or not body.binding_enabled:
                from app.di import get_service_registry
                from app.domain.shared_services.mobile_push_binding import bind_installation
                from app.fastapi_routes.mobile_extensions.backends import current_push_session_id

                sid = current_push_session_id(request, user.id) if request else None
                with (ports.host_database or ports.database)() as db:
                    bind_installation(
                        db,
                        body,
                        user.id,
                        sid,
                        ports.now(),
                        is_expired=get_service_registry().session_manager.has_expired,
                    )
                return format_mobile_response(
                    data={
                        "registered": body.binding_enabled,
                        "binding_sequence": body.binding_sequence,
                    }
                )
            with ports.database() as db:
                row = (
                    db.query(MobileDeviceToken)
                    .filter(
                        MobileDeviceToken.user_id == user.id,
                        MobileDeviceToken.fcm_token == body.fcm_token.strip(),
                    )
                    .first()
                )
                if isinstance(row, MobileDeviceToken) and row.binding_hash:
                    return JSONResponse(
                        format_mobile_response(
                            None, "设备登记需要原安装凭据", success=False, code=409
                        ),
                        status_code=409,
                    )
                if row:
                    record = cast("DeviceTokenRecord", row)
                    record.device_label = body.device_label[:200]
                    record.platform = body.platform[:32]
                    record.fcm_token = body.fcm_token.strip()[:512]
                    record.push_provider = provider
                    record.push_token = token
                    record.product_sku = (body.product_sku or "personal")[:32]
                    record.updated_at = ports.now()
                else:
                    db.add(
                        MobileDeviceToken(
                            user_id=user.id,
                            fcm_token=body.fcm_token.strip(),
                            push_provider=provider,
                            push_token=token,
                            product_sku=(body.product_sku or "personal")[:32],
                            platform=body.platform[:32],
                            device_label=body.device_label[:200],
                        )
                    )
            return format_mobile_response(data={"registered": True})

        self.mobile_device_register = mobile_device_register

        @router.delete("/devices/unregister", response_model=None)
        async def mobile_device_unregister(
            fcm_token: str = Query(..., min_length=8),
            request: Request = None,
            user: MobilePrincipal | None = Depends(get_user),
        ) -> object:
            if user is None:
                return JSONResponse(
                    format_mobile_response(None, "未授权", success=False, code=401),
                    status_code=401,
                )
            ports.ensure_mobile_device_table()
            from app.db.models.mobile_device import MobileDeviceToken

            if request is not None:
                with (ports.host_database or ports.database)() as db:
                    secured = (
                        db.query(MobileDeviceToken)
                        .filter(
                            MobileDeviceToken.user_id == user.id,
                            MobileDeviceToken.fcm_token == fcm_token.strip(),
                            MobileDeviceToken.binding_hash.is_not(None),
                        )
                        .first()
                    )
                    if isinstance(secured, MobileDeviceToken):
                        return JSONResponse(
                            format_mobile_response(
                                None, "解除登记需要原安装凭据和更新序号", success=False, code=409
                            ),
                            status_code=409,
                        )
            with ports.database() as db:
                db.query(MobileDeviceToken).filter(
                    MobileDeviceToken.user_id == user.id,
                    MobileDeviceToken.fcm_token == fcm_token.strip(),
                    MobileDeviceToken.binding_hash.is_(None),
                ).delete()
            return format_mobile_response(data={"unregistered": True})

        self.mobile_device_unregister = mobile_device_unregister

        @router.get("/notifications/pending", response_model=None)
        @router.get("/notifications/pending/ack-required", response_model=None)
        async def mobile_notifications_pending(
            limit: int = Query(50, ge=1, le=200), user: MobilePrincipal | None = Depends(get_user)
        ) -> object:
            """读取待投递通知；只有客户端送达确认可以消费原 outbox。"""
            scope = _inbox_scope(user)
            if user is None or not scope:
                return JSONResponse(
                    format_mobile_response(None, "未授权", success=False, code=401),
                    status_code=401,
                )
            ports.ensure_outbox_table()
            import json as _json

            from app.db.models.mobile_notification import MobileNotificationOutbox
            from app.domain.shared_services.mobile_push import encode_notification_payload

            items: list[dict] = []
            skipped_invalid_count = 0
            with ports.database() as db:
                rows = (
                    db.query(MobileNotificationOutbox)
                    .filter(
                        MobileNotificationOutbox.user_id == user.id,
                        MobileNotificationOutbox.recipient_scope == scope,
                        MobileNotificationOutbox.delivered.is_(False),
                    )
                    .order_by(
                        MobileNotificationOutbox.created_at.asc(), MobileNotificationOutbox.id.asc()
                    )
                    .yield_per(limit)
                )
                for r in rows:
                    try:
                        data = _json.loads(r.data_json)
                        encode_notification_payload(data)
                    except (ValueError, TypeError, RecursionError):
                        skipped_invalid_count += 1
                        continue
                    items.append(
                        {
                            "id": r.id,
                            "title": r.title,
                            "body": r.body,
                            "route": r.route,
                            "channel": r.channel,
                            "data": data,
                        }
                    )
                    if len(items) == limit:
                        break
            if skipped_invalid_count:
                ports.warning(
                    "mobile notification pending: %s",
                    ValueError(f"{skipped_invalid_count} invalid payload(s) retained"),
                )
            return format_mobile_response(data={"notifications": items})

        self.mobile_notifications_pending = mobile_notifications_pending

        def _inbox_scope(user: MobilePrincipal | None) -> str:
            from app.db.models.mobile_notification import notification_recipient_scope
            from app.db.models.user import User

            # A relay fallback or a historical outbox row without a verified
            # recipient binding is not proof of the current tenant's identity.
            return (
                notification_recipient_scope(user)
                if isinstance(user, User) and user.is_active
                else ""
            )

        def _notification_payload(row) -> dict:
            return {
                "id": row.id,
                "title": row.title,
                "body": row.body,
                "route": row.route,
                "channel": row.channel,
                "created_at": row.created_at.isoformat() if row.created_at else None,
                "read_at": row.read_at.isoformat() if row.read_at else None,
                "is_read": row.read_at is not None,
            }

        @router.post("/notifications/{notification_id}/delivered", response_model=None)
        async def confirm_notification_delivery(
            notification_id: int,
            user: MobilePrincipal | None = Depends(get_user),
        ) -> object:
            from app.db.models.mobile_notification import MobileNotificationOutbox

            scope = _inbox_scope(user)
            if user is None or not scope:
                return JSONResponse(
                    format_mobile_response(None, "未授权", success=False, code=401), status_code=401
                )
            ports.ensure_outbox_table()
            with ports.database() as db:
                query = db.query(MobileNotificationOutbox).filter(
                    MobileNotificationOutbox.id == notification_id,
                    MobileNotificationOutbox.user_id == user.id,
                    MobileNotificationOutbox.recipient_scope == scope,
                )
                query.filter(MobileNotificationOutbox.delivered.is_(False)).update(
                    {
                        MobileNotificationOutbox.delivered: True,
                        MobileNotificationOutbox.delivered_at: ports.now(),
                    },
                    synchronize_session=False,
                )
                row = query.one_or_none()
                if row is None:
                    return JSONResponse(
                        format_mobile_response(
                            None, "通知不存在或无权查看", success=False, code=404
                        ),
                        status_code=404,
                    )
                receipt = {
                    "id": row.id,
                    "delivered": row.delivered,
                    "delivered_at": row.delivered_at.isoformat() if row.delivered_at else None,
                }
            return format_mobile_response(data=receipt)

        @router.get("/notifications/inbox", response_model=None)
        async def notification_inbox(
            limit: int = Query(50, ge=1, le=200),
            before_id: int | None = Query(None, ge=1),
            user: MobilePrincipal | None = Depends(get_user),
        ) -> object:
            from app.db.models.mobile_notification import MobileNotificationOutbox

            scope = _inbox_scope(user)
            if user is None or not scope:
                return JSONResponse(
                    format_mobile_response(None, "未授权", success=False, code=401), status_code=401
                )
            ports.ensure_outbox_table()
            with ports.database() as db:
                query = db.query(MobileNotificationOutbox).filter(
                    MobileNotificationOutbox.user_id == user.id,
                    MobileNotificationOutbox.recipient_scope == scope,
                )
                if before_id is not None:
                    query = query.filter(MobileNotificationOutbox.id < before_id)
                rows = query.order_by(MobileNotificationOutbox.id.desc()).limit(limit + 1).all()
                items = [_notification_payload(row) for row in rows[:limit]]
            return format_mobile_response(
                data={
                    "notifications": items,
                    "next_before_id": items[-1]["id"] if len(rows) > limit else None,
                }
            )

        @router.post("/notifications/{notification_id}/read", response_model=None)
        async def mark_notification_read(
            notification_id: int,
            user: MobilePrincipal | None = Depends(get_user),
        ) -> object:
            from app.db.models.mobile_notification import MobileNotificationOutbox

            scope = _inbox_scope(user)
            if user is None or not scope:
                return JSONResponse(
                    format_mobile_response(None, "未授权", success=False, code=401), status_code=401
                )
            ports.ensure_outbox_table()
            with ports.database() as db:
                query = db.query(MobileNotificationOutbox).filter(
                    MobileNotificationOutbox.id == notification_id,
                    MobileNotificationOutbox.user_id == user.id,
                    MobileNotificationOutbox.recipient_scope == scope,
                )
                query.filter(MobileNotificationOutbox.read_at.is_(None)).update(
                    {MobileNotificationOutbox.read_at: ports.now()}, synchronize_session=False
                )
                row = query.one_or_none()
                if row is None:
                    return JSONResponse(
                        format_mobile_response(
                            None, "通知不存在或无权查看", success=False, code=404
                        ),
                        status_code=404,
                    )
                item = _notification_payload(row)
            return format_mobile_response(data=item)
