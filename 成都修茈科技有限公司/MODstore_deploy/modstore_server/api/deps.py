"""Shared FastAPI dependencies for the HTTP layer."""

from __future__ import annotations

from typing import Optional

from fastapi import Depends, Header, HTTPException, Request

from modstore_server.application.auth import (
    AuthApplicationService,
    AuthenticationError,
    ScopeAuthorizationError,
)
from modstore_server.infrastructure.db import get_db
from modstore_server.models import User


def get_current_user(
    authorization: Optional[str] = Header(None),
    request: Request = None,  # type: ignore[assignment]  # Legacy direct JWT callers have no Request.
) -> User:
    from modstore_server.auth_service import PAT_PREFIX, resolve_pat_identity
    from modstore_server.customer_ticket_reader import PREFIX, resolve_reader

    raw = authorization or ""
    if raw.startswith(f"Bearer {PREFIX}"):
        # This is a service principal, never an administrator or a login-capable user.
        return resolve_reader(raw[7:], request)  # type: ignore[return-value]
    if raw.startswith(f"Bearer {PAT_PREFIX}") and request is not None:
        ident = resolve_pat_identity(raw[7:])
        if not ident:
            raise HTTPException(401, "API Token 无效、已吊销或已过期")
        if "release:acceptance:read" in ident.scopes:
            if (set(ident.scopes) != {"release:acceptance:read"} or not ident.user.is_admin
                    or request.method != "GET" or request.url.path != "/api/update-installations/receipts/acceptance"
                    or not request.query_params.get("build_sha", "").strip()
                    or any(len(request.query_params.getlist(k)) > 1 for k in ("build_sha", "version", "channel"))):
                raise HTTPException(403, "仅限管理员按构建读取安装验收汇总")
            request.state.acceptance_counts_only = True
            return ident.user
        routes = {
            ("GET", "/api/update-installations/receipts/acceptance"),
            ("POST", "/api/work-orders/acceptance"),
        }
        if (request.method, request.url.path) not in routes or "release:acceptance" not in ident.scopes:
            raise HTTPException(403, "此入口未声明 release:acceptance 权限")
        return ident.user
    try:
        return AuthApplicationService().current_user_from_authorization(authorization)
    except ScopeAuthorizationError as e:
        raise HTTPException(403, str(e)) from e
    except AuthenticationError as e:
        raise HTTPException(401, str(e)) from e


def require_admin(user: User = Depends(get_current_user)) -> User:
    if not user.is_admin:
        raise HTTPException(403, "需要管理员权限")
    return user


# Legacy names used by existing modules while routers migrate into api/.
_get_current_user = get_current_user
_require_admin = require_admin

__all__ = [
    "_get_current_user",
    "_require_admin",
    "get_current_user",
    "get_db",
    "require_admin",
]
