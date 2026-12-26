"""
ASGI 中间件：网段白名单。

放在 CORS 后、业务中间件前。命中白名单才放行；否则直接 403。
对预检 OPTIONS、配置的 bypass 路径 / 静态资源前缀放行，避免误伤健康检查
和登录页本身。
"""

from __future__ import annotations

import json
import logging

from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.types import ASGIApp, Receive, Scope, Send

from app.security.lan_config import (
    PUBLIC_MARKET_SESSION_PREFIXES,
    get_lan_config,
    lan_guard_path_is_bypassed,
    normalize_lan_guard_path,
)
from app.security.lan_ip import get_client_ip
from app.security.lan_ip import ip_in_cidrs as _ip_in_cidrs
from app.security.license_store import is_ip_explicitly_allowed, touch_allowed_client
from app.utils.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)


def _scope_host(scope: Scope) -> str:
    """Return a normalized HTTP host without trusting forwarded headers."""

    value = Headers(scope=scope).get("host", "").strip().lower()
    if value.startswith("["):
        return value.split("]", 1)[0].lstrip("[")
    return value.split(":", 1)[0]


def _authenticated_public_admin(scope: Scope, cfg) -> bool:
    """Only a live market admin on a configured host can cross the API network gate."""
    host = _scope_host(scope)
    if not host or host not in cfg.public_admin_hosts:
        return False

    path = str(scope.get("path") or "/")
    if path.startswith("/fhd-api/"):
        path = path.removeprefix("/fhd-api")
    if not path.startswith(("/api/", "/ws/")):
        return False

    try:
        from app.application.session_account_meta import load_session_account_meta
        from app.infrastructure.auth.dependencies import (
            resolve_session_user,
            session_id_from_request,
        )

        request = Request(scope)
        session_id = session_id_from_request(request)
        if not session_id:
            return False
        user = resolve_session_user(request)
        if user is None or not bool(getattr(user, "is_active", True)):
            return False
        meta = load_session_account_meta(session_id) or {}
        return bool(meta.get("account_kind") == "admin" and meta.get("market_is_admin"))
    except RECOVERABLE_ERRORS:
        logger.warning("public admin session validation failed: host=%s path=%s", host, path, exc_info=True)
        return False


def _is_public_market_request(scope: Scope, cfg) -> bool:
    host = _scope_host(scope)
    if not host or host not in cfg.public_market_hosts:
        return False
    path = normalize_lan_guard_path(scope.get("path") or "/")
    if path.startswith("/fhd-api/"):
        path = path.removeprefix("/fhd-api")
    page = path.startswith("/mod/") or path.rstrip("/") in {
        "/vite.svg", "/ai-butler-female-avatar-v1.png", "/ai-butler-male-avatar-v1.jpg",
        "/settings", "/persy/knowledge", "/ai-ecosystem", "/employee-workbench",
        "/workflow-employee-space", "/workflow-employee-space/stitch-full", "/business-docking",
        "/attendance-industry", "/qsm-pro", "/taiyangniao-pro", "/kellai", "/materials",
        "/purchase", "/print", "/printer-list", "/template-preview", "/approval-hub/workspace",
    }
    if page and scope.get("method") in ("GET", "HEAD"):
        # Only Vue pages and static artwork. API permissions and LAN administrator status are independent.
        from app.infrastructure.auth.dependencies import resolve_session_user

        user = resolve_session_user(Request(scope))
        return user is not None and bool(getattr(user, "is_active", True))
    return any(path == p or path.startswith(p + "/") for p in PUBLIC_MARKET_SESSION_PREFIXES)


async def _send_json(send: Send, status: int, body: dict) -> None:
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json; charset=utf-8"),
                (b"content-length", str(len(payload)).encode("ascii")),
                (b"x-lan-guard", b"cidr-blocked"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": payload, "more_body": False})


class LanCidrGuard:
    """ASGI 中间件：在管道最外层做网段过滤。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        cfg = get_lan_config()
        if not cfg.enabled:
            await self.app(scope, receive, send)
            return

        method = (scope.get("method") or "GET").upper()
        path = scope.get("path") or "/"

        if method == "OPTIONS" or lan_guard_path_is_bypassed(path, cfg):
            await self.app(scope, receive, send)
            return

        if _is_public_market_request(scope, cfg):
            scope.setdefault("state", {})["lan_public_market_bypass"] = True
            await self.app(scope, receive, send)
            return

        cidrs = cfg.cidr_objects()
        if not cidrs:
            await self.app(scope, receive, send)
            return

        client_ip = get_client_ip(scope, cfg.trusted_proxies)
        if _ip_in_cidrs(client_ip or "", cidrs) or is_ip_explicitly_allowed(client_ip or ""):
            scope.setdefault("state", {})["lan_client_ip"] = client_ip
            try:
                touch_allowed_client(client_ip or "")
            except RECOVERABLE_ERRORS:
                logger.debug("touch_allowed_client failed for ip=%s", client_ip, exc_info=True)
            await self.app(scope, receive, send)
            return

        if _authenticated_public_admin(scope, cfg):
            scope.setdefault("state", {}).update(
                lan_public_admin_session=True, lan_is_admin=True, lan_client_ip=client_ip
            )
            await self.app(scope, receive, send)
            return

        logger.warning("LAN CIDR blocked: ip=%s path=%s", client_ip, path)
        await _send_json(
            send,
            403,
            {
                "success": False,
                "error": "lan_blocked",
                "message": "访问被局域网模式拒绝：当前 IP 不在白名单网段内",
                "ip": client_ip,
            },
        )
