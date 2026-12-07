"""Shared host session binding and transactional one-time refresh claims."""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

REFRESH_PROTOCOL = "durable-v1"


def live_token_session_user(db: Any, payload: dict[str, Any]) -> Any | None:
    """Always check the host-session authority, never cached JWT claims.

    Role changes delete the original session row in the same transaction.
    A signed access/refresh token without a surviving matching session must
    not remain usable on another process after revocation.
    """
    session_id = payload.get("session_id")
    user_id = payload.get("user_id")
    if type(session_id) is not str or not session_id or type(user_id) is not int or user_id <= 0:
        return None
    from app.db.models.user import Session as UserSession
    from app.infrastructure.session.session_manager import session_has_expired

    row = (
        db.query(UserSession)
        .filter(UserSession.session_id == session_id, UserSession.user_id == user_id)
        .first()
    )
    if row is None or row.user is None or not row.user.is_active or session_has_expired(db, row):
        return None
    return row.user


def consume_refresh_jti(db: Any, jti: str, expires_at: int, now: int) -> bool:
    """Caller must commit before releasing replacement tokens to the client."""
    if (
        not isinstance(jti, str)
        or not jti
        or len(jti) > 64
        or type(expires_at) is not int
        or not now < expires_at <= 2**63 - 1
    ):
        return False
    # Expired tokens have already been rejected cryptographically. Indexed cleanup
    # keeps the store bounded by valid token lifetime without enabling valid replay.
    db.execute(text("DELETE FROM web_refresh_token_uses WHERE expires_at < :now"), {"now": now})
    try:
        with db.begin_nested():
            db.execute(
                text(
                    "INSERT INTO web_refresh_token_uses (jti, expires_at) "
                    "VALUES (:jti, :expires_at)"
                ),
                {"jti": jti, "expires_at": expires_at},
            )
        return True
    except IntegrityError:
        return False
