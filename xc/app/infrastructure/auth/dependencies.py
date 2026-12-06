"""FastAPI dependencies for live user identity, permissions, and database write tokens."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import Header, HTTPException, Request
from starlette.requests import HTTPConnection

from app.utils.operational_errors import RECOVERABLE_ERRORS


class CurrentUser:
    """简化用户上下文（现阶段以 user_id 为主要标识符）。"""

    def __init__(self, user_id: int | None, raw_header: str | None = None):
        self.user_id = user_id
        self.raw_header = raw_header

    @property
    def is_identified(self) -> bool:
        return self.user_id is not None

    def __repr__(self) -> str:
        return f"CurrentUser(user_id={self.user_id})"


def get_current_user(
    request: Request,
    x_user_id: str | None = Header(default=None, alias="X-User-ID"),
) -> CurrentUser:
    """Resolve the authenticated session. A supplied user ID is never identity proof."""
    user = resolve_session_user(request)
    if user is not None and not getattr(user, "is_active", True):
        raise HTTPException(
            status_code=403,
            detail={
                "success": False,
                "message": {"code": "ACCOUNT_DISABLED", "message": "账户已被禁用"},
            },
        )
    if user is not None and getattr(user, "id", None) is not None:
        return CurrentUser(user_id=int(user.id), raw_header=x_user_id)
    from app.infrastructure.auth.agent_principal import verified_mobile_principal

    mobile = verified_mobile_principal(request.headers.get("Authorization", ""))
    return CurrentUser(user_id=int(mobile[0].user_id) if mobile else None, raw_header=x_user_id)


def require_identified_user(
    request: Request,
    x_user_id: str | None = Header(default=None, alias="X-User-ID"),
) -> CurrentUser:
    """严格版：若未提供合法会话用户则返回 401。"""
    user = get_current_user(request, x_user_id=x_user_id)
    if not user.is_identified:
        raise HTTPException(
            status_code=401,
            detail={
                "error": "user_id_required",
                "message": "请先登录后再执行此操作。",
            },
        )
    return user


def session_id_from_request(request: HTTPConnection) -> str:
    from app.infrastructure.auth.client_shell_session import session_cookie_name_for_request

    headers = getattr(request, "headers", {}) or {}
    cookies = getattr(request, "cookies", {}) or {}
    # 移动端 AuthInterceptor 显式发 X-Session-ID；优先用，避免把 JWT 当 session_id 解析失败。
    x_sid_raw = headers.get("X-Session-ID") or ""
    x_sid = x_sid_raw.strip() if isinstance(x_sid_raw, str) else ""
    if x_sid:
        return x_sid
    cookie_name = session_cookie_name_for_request(request)
    cookie_raw = cookies.get(cookie_name) or ""
    cookie_sid = cookie_raw.strip() if isinstance(cookie_raw, str) else ""
    auth_raw = headers.get("Authorization") or ""
    auth = auth_raw if isinstance(auth_raw, str) else ""
    if auth.startswith("Bearer "):
        bearer = auth[7:].strip()
        # 桌面智能对话会附带市场 Authorization: Bearer，不能盖掉本地 session_id Cookie，
        # 否则 IndustryContext 租户为空 → ORM fail-closed → customers.query 假阴性「暂无数据」。
        if cookie_sid:
            return cookie_sid
        return bearer
    return cookie_sid


def resolve_session_user(request: HTTPConnection) -> Any | None:
    return resolve_session_user_id(session_id_from_request(request))


def resolve_session_user_id(sid: str) -> Any | None:
    if not sid:
        return None
    from app.application.facades.session_facade import get_session_service

    # 桌面进程：存量 admin 会话一律作废（管理端仅网页）
    try:
        from app.application.desktop_admin_gate import assert_desktop_allows_session_id

        if assert_desktop_allows_session_id(sid) is not None:
            return None
    except RECOVERABLE_ERRORS:
        pass
    user = get_session_service().validate_session(sid)
    if user is not None:
        return user
    # 增量无状态 JWT（XCAGI_WEB_JWT_AUTH=1 时）：Bearer 非有效 session 时尝试 web JWT 验签。
    # 默认关 → 现有有状态 session 行为零变化。
    try:
        from app.security.web_jwt import resolve_user_from_web_jwt
    except ImportError:
        return None
    return resolve_user_from_web_jwt(sid)


def get_logged_in_user(request: Request) -> Any:
    user = resolve_session_user(request)
    if not user:
        raise HTTPException(
            status_code=401,
            detail={
                "success": False,
                "message": {"code": "UNAUTHORIZED", "message": "请先登录"},
            },
        )
    if not getattr(user, "is_active", True):
        raise HTTPException(
            status_code=403,
            detail={
                "success": False,
                "message": {"code": "ACCOUNT_DISABLED", "message": "账户已被禁用"},
            },
        )
    return user


def require_permission(permission_code: str) -> Callable[..., Any]:
    def _dependency(request: Request) -> Any:
        user = get_logged_in_user(request)
        from app.application.facades.session_facade import get_auth_service

        if not get_auth_service().has_permission(user, permission_code):
            raise HTTPException(
                status_code=403,
                detail={
                    "success": False,
                    "message": {"code": "FORBIDDEN", "message": "权限不足"},
                },
            )
        return user

    return _dependency


def require_admin_user(request: Request) -> Any:
    """要求当前登录用户 tier == "admin"，否则返回 403。

    用于行业切换等仅限管理端操作的敏感路由。
    """
    user = get_logged_in_user(request)
    tier = str(getattr(user, "tier", "") or "").strip()
    if tier != "admin":
        raise HTTPException(
            status_code=403,
            detail={
                "success": False,
                "message": {
                    "code": "ADMIN_ONLY",
                    "message": "仅管理端账号可执行此操作",
                },
            },
        )
    return user
