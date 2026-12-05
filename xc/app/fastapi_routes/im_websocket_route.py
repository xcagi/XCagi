"""IM websocket route."""

from __future__ import annotations

import asyncio
import importlib
import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool
from starlette.websockets import WebSocketState

from app.infrastructure.auth.agent_stream import STREAM_AUTH_ERRORS
from app.utils.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger("app.fastapi_routes.im_routes")
router = APIRouter()


def _facade():
    return importlib.import_module("app.fastapi_routes.im_routes")


def _proactive_tenant(ws: WebSocket, uid: int) -> str | None:
    """Resolve the current tenant from the validated session, not socket arguments."""
    from app.application.facades.session_facade import get_session_service

    cookie_name = getattr(_facade().Config, "SESSION_COOKIE_NAME", "session_id")
    sid = ws.cookies.get(cookie_name) or ws.query_params.get("session_id")
    if not sid:
        return None
    user = get_session_service().validate_session(str(sid).strip())
    if user is None or not getattr(user, "is_active", True) or int(user.id) != uid:
        return None
    tenant = getattr(user, "tenant_id", None)
    return str(tenant) if type(tenant) is int and tenant > 0 else None


async def _drain_proactive(ws: WebSocket, uid: int) -> None:
    from app.application.proactive.service import ProactiveService

    # Existing socket host owns the send. No producer process touches this socket.
    try:
        tenant = await run_in_threadpool(_proactive_tenant, ws, uid)
        if tenant is None:
            return
        service = ProactiveService(tenant_id=tenant)
        for _ in range(20):
            event = await run_in_threadpool(service.claim_in_app, uid)
            if event is None:
                return
            if await run_in_threadpool(_proactive_tenant, ws, uid) != tenant:
                return  # Unknown claim must not cross a changed account boundary.
            await ws.send_json(event)
            await run_in_threadpool(
                service.finish_in_app, event["event_id"], uid, delivered=True
            )
    except RECOVERABLE_ERRORS:
        logger.warning("proactive outbox unavailable", exc_info=True)


@router.websocket("/ws/im")
async def im_websocket(ws: WebSocket):
    host = _facade()
    host._ensure_schema()
    await ws.accept()
    uid = await run_in_threadpool(host._resolve_ws_user_id, ws)
    if uid is None:
        await ws.close(code=4401, reason="unauthorized")
        return

    async def authorize() -> bool:
        try:
            return bool(await run_in_threadpool(host._resolve_ws_user_id, ws) == uid)
        except STREAM_AUTH_ERRORS:
            return False

    await host.im_ws_hub.connect(uid, ws, authorize=authorize)
    try:
        await _drain_proactive(ws, uid)
        while True:
            try:
                raw = await asyncio.wait_for(ws.receive_text(), timeout=5)
            except TimeoutError:
                if not await authorize():
                    await ws.close(code=4401, reason="unauthorized")
                    return
                await _drain_proactive(ws, uid)
                continue
            if not await authorize():
                await ws.close(code=4401, reason="unauthorized")
                return
            if raw.strip().lower() in {"ping", '{"type":"ping"}'}:
                await ws.send_text('{"type":"pong"}')
            await _drain_proactive(ws, uid)
    except WebSocketDisconnect:
        pass
    except RuntimeError:
        # Fanout can close a revoked socket while this receive loop is active.
        if ws.application_state != WebSocketState.DISCONNECTED:
            raise
    finally:
        await host.im_ws_hub.disconnect(uid, ws)
