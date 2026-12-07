"""Resolve the current user's desktop presence scope from the authenticated credential."""

from __future__ import annotations

from fastapi import Request

from app.application.mobile_extensions.protocols import MobilePrincipal
from app.db.models.user import Session
from app.db.session import get_host_db
from app.infrastructure.auth.dependencies import session_id_from_request
from app.infrastructure.auth.mobile_session import ADMIN_ACCOUNT_KINDS
from app.security.mobile_jwt import verify_mobile_jwt
from app.security.web_jwt import verify_web_jwt


def mobile_presence_scope(request: Request, user: MobilePrincipal) -> str:
    uid = int(user.id)
    if uid <= 0:
        return ""
    authorization = request.headers.get("authorization", "")
    payload = (
        verify_mobile_jwt(authorization[7:].strip())
        if authorization.startswith("Bearer ")
        else None
    )
    if payload and payload.get("typ") == "access" and payload.get("user_id") == uid:
        kind = payload.get("account_kind")
    else:
        sid = session_id_from_request(request)
        if not sid:
            return ""
        # A web JWT is an alias for its original live host session.
        if sid.count(".") == 2:
            web = verify_web_jwt(sid)
            if web and web.get("typ") == "access" and web.get("user_id") == uid:
                sid = str(web.get("session_id") or "")
        with get_host_db() as db:
            kind = db.query(Session.account_kind).filter_by(session_id=sid, user_id=uid).scalar()
    kind = "admin" if kind in ADMIN_ACCOUNT_KINDS else kind
    if kind not in {"admin", "enterprise", "personal"}:
        return ""
    tenant = str(getattr(user, "tenant_id", "") or "")
    return f"{kind}:{tenant}"
