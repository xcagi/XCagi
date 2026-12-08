"""PC 扫码登录 nonce 存储（对标钉钉 PC 端手机确认）。"""

from __future__ import annotations

import heapq
import secrets
import threading
import time
from typing import Any

_lock = threading.Lock()
_qr_sessions: dict[str, dict[str, Any]] = {}
# Keep the old expired response briefly for polling clients, without login data.
_EXPIRED_RETENTION_SECONDS = 120
_deadlines: list[tuple[int, str]] = []


def _prune_expired_locked(now: int) -> None:
    """Process due deadlines only; caller holds _lock."""
    while _deadlines and _deadlines[0][0] < now:
        deadline, qr_id = heapq.heappop(_deadlines)
        rec = _qr_sessions.get(qr_id)
        if rec is None:
            continue
        exp = int(rec["exp"])
        purge_at = exp + _EXPIRED_RETENTION_SECONDS
        if rec["status"] == "expired":
            if deadline == purge_at:
                _qr_sessions.pop(qr_id, None)
        elif deadline == exp:
            if purge_at < now:
                _qr_sessions.pop(qr_id, None)
                continue
            rec["status"] = "expired"
            rec["session_id"] = None
            rec["login_payload"] = None
            rec["client_hint"] = ""
            heapq.heappush(_deadlines, (purge_at, qr_id))


def issue_auth_qr(
    *,
    client_hint: str = "",
    ttl_seconds: int = 120,
    account_kind: str = "enterprise",
) -> dict[str, Any]:
    qr_id = secrets.token_urlsafe(18)
    poll_secret = secrets.token_urlsafe(12)
    exp = int(time.time()) + ttl_seconds
    kind = str(account_kind or "enterprise").strip().lower()
    if kind not in {"personal", "enterprise", "admin"}:
        kind = "enterprise"
    payload = {
        "qr_id": qr_id,
        "poll_secret": poll_secret,
        "status": "pending",
        "exp": exp,
        "client_hint": (client_hint or "")[:256],
        "account_kind": kind,
        "session_id": None,
        "login_payload": None,
    }
    with _lock:
        _prune_expired_locked(int(time.time()))
        _qr_sessions[qr_id] = payload
        heapq.heappush(_deadlines, (exp, qr_id))
    return {
        "qr_id": qr_id,
        "poll_secret": poll_secret,
        "expires_at": exp,
        "client_hint": payload["client_hint"],
        "account_kind": kind,
    }


def get_auth_qr(qr_id: str) -> dict[str, Any] | None:
    with _lock:
        _prune_expired_locked(int(time.time()))
        rec = _qr_sessions.get((qr_id or "").strip())
        if not rec:
            return None
        return dict(rec)


def poll_auth_qr(qr_id: str, poll_secret: str) -> dict[str, Any] | None:
    rec = get_auth_qr(qr_id)
    if not rec:
        return None
    if rec.get("poll_secret") != (poll_secret or "").strip():
        return None
    return rec


def confirm_auth_qr(
    qr_id: str,
    *,
    session_id: str,
    login_payload: dict[str, Any],
) -> bool:
    sid = (qr_id or "").strip()
    with _lock:
        _prune_expired_locked(int(time.time()))
        rec = _qr_sessions.get(sid)
        if not rec:
            return False
        if rec["status"] != "pending" or not (session_id or "").strip():
            return False
        rec["status"] = "confirmed"
        rec["session_id"] = (session_id or "").strip()
        rec["login_payload"] = dict(login_payload or {})
    return True


def consume_confirmed_qr(qr_id: str, poll_secret: str) -> dict[str, Any] | None:
    sid = (qr_id or "").strip()
    with _lock:
        _prune_expired_locked(int(time.time()))
        rec = _qr_sessions.get(sid)
        if not rec or rec.get("poll_secret") != (poll_secret or "").strip():
            return None
        if rec["status"] == "expired":
            return {"status": "expired"}
        if rec.get("status") != "confirmed":
            return dict(rec)
        out = dict(rec)
        _qr_sessions.pop(sid, None)
    return out
