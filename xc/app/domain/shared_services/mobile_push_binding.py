"""Host-session and installation-bound handoff of one mobile push destination."""

from __future__ import annotations

import hashlib

from fastapi import HTTPException
from sqlalchemy import func, text

from app.db.models.mobile_device import MobileDeviceToken
from app.db.models.user import Session, User
from app.infrastructure.auth.dependencies import session_id_from_request
from app.infrastructure.session.session_manager import session_has_expired
from app.security.mobile_jwt import verify_mobile_jwt


def endpoint_id(provider, token):
    return hashlib.sha256((provider + "\0" + token).encode()).hexdigest()


def current_session_id(request, owner):
    auth = request.headers.get("authorization", "")
    if auth.startswith("Bearer "):
        claims = verify_mobile_jwt(auth[7:].strip()) or {}
        if claims.get("typ") != "access" or str(claims.get("user_id")) != str(owner):
            return None
        return claims.get("session_id")
    return session_id_from_request(request)


def live_session(db, owner, *, session_id=None, row_id=None):
    if not session_id and not row_id:
        return None
    user = db.get(User, int(owner))
    if user is None or not user.is_active:
        return None
    query = db.query(Session).filter(Session.user_id == owner)
    row = (
        query.filter(Session.session_id == session_id)
        if session_id
        else query.filter(Session.id == row_id)
    ).one_or_none()
    if row is None or session_has_expired(db, row):
        return None
    if row.tenant_id is not None and row.tenant_id != user.tenant_id:
        return None
    return row, user.tenant_id


def lock_bindings(db, *keys):
    dialect = db.get_bind().dialect.name
    if dialect == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))
    elif dialect == "postgresql":
        for key in sorted(set(keys)):
            lock_id = int.from_bytes(bytes.fromhex(key[:16]), "big", signed=True)
            db.execute(text("SELECT pg_advisory_xact_lock(CAST(:id AS bigint))"), {"id": lock_id})
    else:
        raise RuntimeError("unsupported mobile push binding database")


def bind_installation(db, body, owner, session_id, now):
    token = (body.push_token or body.fcm_token).strip()
    provider = (body.push_provider or "fcm").strip().lower()
    if (
        not token
        or len(token) > 512
        or len(body.fcm_token.strip()) > 512
        or not body.installation_proof
        or body.binding_sequence <= 0
        or provider == "fcm"
        and token != body.fcm_token.strip()
    ):
        raise HTTPException(400, "设备凭据与登记序号必填")
    proof = hashlib.sha256(body.installation_proof.encode()).hexdigest()
    endpoint = endpoint_id(provider, token)
    lock_bindings(db, proof, endpoint)
    live = live_session(db, owner, session_id=session_id)
    if live is None:
        raise HTTPException(403, "设备登记需要当前有效的宿主账号会话")
    session, tenant = live
    digest = hashlib.sha256(session.session_id.encode()).hexdigest()
    model = MobileDeviceToken
    row = db.query(model).filter_by(binding_hash=proof).with_for_update().one_or_none()
    target = db.query(model).filter_by(endpoint_hash=endpoint).with_for_update().one_or_none()
    if target is not None and target is not row:
        raise HTTPException(409, "此通知渠道已绑定另一安装实例")
    if row is not None:
        if body.binding_sequence < row.binding_sequence:
            raise HTTPException(409, "设备登记序号已过期")
        if body.binding_sequence == row.binding_sequence:
            if (row.user_id, row.session_digest, row.endpoint_hash) != (
                owner,
                digest if body.binding_enabled else None,
                endpoint,
            ):
                raise HTTPException(409, "设备登记序号与原请求冲突")
            return
    if not body.binding_enabled:
        if row is None or row.user_id != owner or row.endpoint_hash != endpoint:
            raise HTTPException(409, "无法核对当前设备登记")
        row.binding_sequence = body.binding_sequence
        row.session_row_id = row.session_digest = None
        return
    # A claimed provider token is insufficient to transfer a legacy owner's device.
    # Preserve ambiguous historical records pending verification by their original accounts.
    legacy = (
        db.query(model)
        .filter(
            model.binding_hash.is_(None),
            func.lower(func.trim(func.coalesce(model.push_provider, "fcm"))).in_(
                (provider, "") if provider == "fcm" else (provider,)
            ),
            func.trim(func.coalesce(func.nullif(model.push_token, ""), model.fcm_token)) == token,
        )
        .with_for_update()
        .all()
    )
    if (
        len(legacy) > 1
        or any(item.user_id != owner for item in legacy)
        or (row is not None and legacy)
    ):
        raise HTTPException(409, "历史设备归属需要原账号核对")
    if legacy:
        row = legacy[0]
    if row is None:
        row = model()
        db.add(row)
    row.user_id = owner
    row.fcm_token = body.fcm_token.strip()
    row.push_provider, row.push_token = provider, token
    row.binding_hash, row.endpoint_hash = proof, endpoint
    row.binding_sequence, row.session_row_id, row.binding_tenant_id = (
        body.binding_sequence,
        session.id,
        tenant,
    )
    row.session_digest = digest
    row.device_label, row.platform, row.product_sku, row.updated_at = (
        body.device_label,
        body.platform,
        body.product_sku,
        now,
    )


def eligible(db, row):
    if not getattr(row, "binding_hash", None):
        # Before an installation has migrated, the transport is only an opaque wakeup.
        return True
    provider = str(row.push_provider or "fcm").strip().lower()
    token = str(row.push_token or row.fcm_token or "").strip()
    if row.endpoint_hash != endpoint_id(provider, token):
        return False
    live = live_session(db, row.user_id, row_id=row.session_row_id)
    return (
        live is not None
        and live[1] == row.binding_tenant_id
        and hashlib.sha256(live[0].session_id.encode()).hexdigest() == row.session_digest
    )
