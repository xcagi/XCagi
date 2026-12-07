"""XCAGI Android 客户端 JWT（aud=xcagi-mobile，与小程序 JWT 区分）。

基于 PyJWT：强制 HS256 算法白名单、校验 iss/aud/exp；refresh token 一次性使用
（与 Web 共用宿主数据库的原子消费登记）。
"""

from __future__ import annotations

import logging
import time
import uuid
from typing import Any

import jwt
from sqlalchemy.exc import SQLAlchemyError

from app.security.jwt_signing_key import resolve_jwt_signing_key
from app.security.refresh_tokens import (
    REFRESH_PROTOCOL,
    consume_refresh_jti,
    live_token_session_user,
)
from app.utils.operational_errors import INFRA_TRANSIENT

logger = logging.getLogger(__name__)

MOBILE_JWT_AUD = "xcagi-mobile"
MOBILE_JWT_ISS = "xcagi-mobile"
MOBILE_JWT_ALG = "HS256"
MOBILE_ACCESS_TTL_HOURS = 24
MOBILE_REFRESH_TTL_HOURS = 168


class RefreshStoreUnavailable(RuntimeError):
    """The host could not confirm the refresh transaction."""


def _secret_key() -> str:
    """稳定签名密钥：环境变量优先，未配置时使用持久化实例密钥（跨重启有效）。"""
    return resolve_jwt_signing_key()


def verify_mobile_jwt(token: str) -> dict[str, Any] | None:
    """校验移动端 JWT：HS256 白名单 + iss/aud/exp 必校验。失败返回 None。"""
    try:
        return jwt.decode(
            token,
            _secret_key(),
            algorithms=[MOBILE_JWT_ALG],
            audience=MOBILE_JWT_AUD,
            issuer=MOBILE_JWT_ISS,
            options={"require": ["exp", "aud", "iss"]},
        )
    except jwt.PyJWTError as exc:
        logger.debug("mobile jwt verify failed: %s", exc)
        return None


def mobile_bearer_requires_desktop(authorization: str) -> bool:
    """Scope a verified pairing credential at the local-execution HTTP boundary."""
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return False
    claims = verify_mobile_jwt(token.strip()) or {}
    sid = str(claims.get("session_id") or "")
    if sid.startswith("mobile-relay-cloud-"):
        return True
    if not sid.startswith("mobile-relay-") or sid.startswith("mobile-relay-local-"):
        return False
    # Older local and cloud exchanges minted indistinguishable signed sessions.
    # Only the desktop can accept such a session without trusting its origin.
    from app.utils.deployment import is_desktop_mode

    return not is_desktop_mode()


def issue_mobile_tokens(
    *,
    user_id: int,
    session_id: str,
    account_kind: str = "enterprise",
    username: str = "",
) -> dict[str, str]:
    access = _issue_token(
        user_id=user_id,
        session_id=session_id,
        account_kind=account_kind,
        username=username,
        ttl_hours=MOBILE_ACCESS_TTL_HOURS,
        token_type="access",
    )
    refresh = _issue_token(
        user_id=user_id,
        session_id=session_id,
        account_kind=account_kind,
        username=username,
        ttl_hours=MOBILE_REFRESH_TTL_HOURS,
        token_type="refresh",
    )
    return {"access_token": access, "refresh_token": refresh}


def refresh_mobile_access_token(refresh_token: str) -> dict[str, str] | None:
    payload = verify_mobile_jwt(refresh_token)
    if (
        not payload
        or payload.get("typ") != "refresh"
        or payload.get("refresh_protocol") != REFRESH_PROTOCOL
    ):
        return None
    jti, uid, sid = payload.get("jti"), payload.get("user_id"), payload.get("session_id")
    if (
        type(uid) is not int
        or not isinstance(sid, str)
        or not sid
        or not isinstance(jti, str)
        or len(jti) != 32
    ):
        return None

    from app.db.session import get_host_db
    from app.infrastructure.auth.mobile_session import ADMIN_ACCOUNT_KINDS, current_mobile_admin

    account_kind = str(payload.get("account_kind") or "enterprise")
    is_admin = account_kind.strip().lower() in ADMIN_ACCOUNT_KINDS
    if is_admin and current_mobile_admin(uid, sid) is None:
        return None
    try:
        with get_host_db() as db:
            if (
                not is_admin
                and not sid.startswith("mobile-relay-")
                and live_token_session_user(db, payload) is None
            ):
                return None
            if not consume_refresh_jti(db, f"mobile:{jti}", payload.get("exp"), int(time.time())):
                return None
            rotated = issue_mobile_tokens(
                user_id=uid,
                session_id=sid,
                account_kind=account_kind,
                username=str(payload.get("username") or ""),
            )
        return rotated
    except (SQLAlchemyError, *INFRA_TRANSIENT) as exc:
        raise RefreshStoreUnavailable("mobile refresh store unavailable") from exc


def _issue_token(
    *,
    user_id: int,
    session_id: str,
    account_kind: str,
    username: str,
    ttl_hours: int,
    token_type: str,
) -> str:
    now = int(time.time())
    payload = {
        "aud": MOBILE_JWT_AUD,
        "iss": MOBILE_JWT_ISS,
        "typ": token_type,
        "user_id": user_id,
        "session_id": session_id,
        "account_kind": account_kind,
        "username": username,
        "iat": now,
        "exp": now + ttl_hours * 3600,
        "jti": uuid.uuid4().hex,
    }
    if token_type == "refresh":
        payload["refresh_protocol"] = REFRESH_PROTOCOL
    return jwt.encode(payload, _secret_key(), algorithm=MOBILE_JWT_ALG)


def user_id_from_mobile_bearer(authorization: str | None) -> int | None:
    if not authorization or not authorization.startswith("Bearer "):
        return None
    payload = verify_mobile_jwt(authorization[7:].strip())
    if not payload or payload.get("typ") != "access":
        return None
    uid = payload.get("user_id")
    return int(uid) if uid is not None else None
