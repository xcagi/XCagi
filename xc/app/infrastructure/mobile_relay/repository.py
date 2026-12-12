"""SQL schema, device authentication and public projections for the cloud relay."""

from __future__ import annotations

import base64
import hashlib
import secrets
from ipaddress import IPv6Address
from typing import Any

from sqlalchemy import inspect as sa_inspect
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.application.mobile_relay_ports import Database, Projection, Schema
from app.domain.shared_services.mobile_relay_utils import (
    DESKTOP_ONLINE_LEASE_SECONDS,
    _lease_cutoff,
    _relay_port,
    _row_dict,
    _token_hash,
    _utc_now,
)
from app.infrastructure.mobile_relay.presence import ensure_presence_scope


def _ensure_public_key_column(db: Session) -> None:
    """旧库补列：公钥只增不改，缺列时按空串补齐。"""
    inspector = sa_inspect(db.get_bind())
    if not inspector.has_table("mobile_relay_desktops"):
        return
    columns = {str(c["name"]) for c in inspector.get_columns("mobile_relay_desktops")}
    if "desktop_public_key" in columns:
        return
    db.execute(
        text(
            "ALTER TABLE mobile_relay_desktops "
            "ADD COLUMN desktop_public_key VARCHAR(256) NOT NULL DEFAULT ''"
        )
    )


def _ensure_request_key_column(db: Session) -> None:
    """Upgrade existing relay rows without changing their legacy task identity."""
    connection = db.connection()
    if "client_request_id" in {
        str(column["name"]) for column in sa_inspect(connection).get_columns("mobile_relay_tasks")
    }:
        return
    try:
        with db.begin_nested():
            db.execute(
                text(
                    "ALTER TABLE mobile_relay_tasks "
                    "ADD COLUMN client_request_id VARCHAR(160) NOT NULL DEFAULT ''"
                )
            )
    except DBAPIError:
        # Another startup may have completed the same additive migration.
        if "client_request_id" not in {
            str(column["name"])
            for column in sa_inspect(connection).get_columns("mobile_relay_tasks")
        }:
            raise


def ensure_tables(db: Session) -> None:
    db.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS mobile_relay_desktops (
                relay_id VARCHAR(64) PRIMARY KEY,
                pairing_code VARCHAR(16) UNIQUE NOT NULL,
                desktop_token_hash VARCHAR(128) NOT NULL,
                desktop_label VARCHAR(200) NOT NULL DEFAULT '',
                device_id VARCHAR(128) NOT NULL DEFAULT '',
                relay_base_url VARCHAR(512) NOT NULL DEFAULT '',
                status VARCHAR(32) NOT NULL DEFAULT 'pending',
                mobile_user_id INTEGER,
                mobile_username VARCHAR(200) NOT NULL DEFAULT '',
                capabilities_json TEXT NOT NULL DEFAULT '{}',
                desktop_public_key VARCHAR(256) NOT NULL DEFAULT '',
                last_seen_at VARCHAR(64),
                presence_scope TEXT NOT NULL DEFAULT '',
                expires_at VARCHAR(64) NOT NULL,
                created_at VARCHAR(64) NOT NULL,
                updated_at VARCHAR(64) NOT NULL
            )
            """
        )
    )
    db.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS mobile_relay_tasks (
                task_id VARCHAR(64) PRIMARY KEY,
                relay_id VARCHAR(64) NOT NULL,
                kind VARCHAR(64) NOT NULL DEFAULT 'codex.invoke',
                payload_json TEXT NOT NULL DEFAULT '{}',
                status VARCHAR(32) NOT NULL DEFAULT 'queued',
                result_json TEXT NOT NULL DEFAULT '{}',
                created_by_user_id INTEGER,
                presence_scope TEXT NOT NULL DEFAULT '',
                client_request_id VARCHAR(160) NOT NULL DEFAULT '',
                created_at VARCHAR(64) NOT NULL,
                updated_at VARCHAR(64) NOT NULL,
                claimed_at VARCHAR(64),
                completed_at VARCHAR(64)
            )
            """
        )
    )
    db.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_mobile_relay_desktops_user "
            "ON mobile_relay_desktops(mobile_user_id)"
        )
    )
    db.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_mobile_relay_tasks_relay_status "
            "ON mobile_relay_tasks(relay_id, status, created_at)"
        )
    )
    _ensure_public_key_column(db)
    _ensure_request_key_column(db)
    ensure_presence_scope(db, "mobile_relay_desktops")
    ensure_presence_scope(db, "mobile_relay_tasks")


def list_desktops(
    *, user_id: int, database: Database, ensure_schema: Schema, project: Projection
) -> list[dict[str, Any]]:
    """Original account-level routing lookup used by the host's dispatch workers."""
    return _read_desktops(
        """SELECT * FROM mobile_relay_desktops
           WHERE mobile_user_id = :user_id AND status = 'paired' ORDER BY updated_at DESC""",
        {"user_id": user_id},
        database,
        ensure_schema,
        project,
    )


def list_presence_desktops(
    *,
    user_id: int,
    presence_scope: str | None,
    database: Database,
    ensure_schema: Schema,
    project: Projection,
) -> list[dict[str, Any]]:
    if not presence_scope:
        return []
    return _read_desktops(
        """SELECT * FROM mobile_relay_desktops WHERE mobile_user_id = :user_id
           AND status = 'paired' AND presence_scope = :scope ORDER BY updated_at DESC""",
        {"user_id": user_id, "scope": presence_scope},
        database,
        ensure_schema,
        project,
    )


def _read_desktops(
    statement: str,
    params: dict[str, Any],
    database: Database,
    ensure_schema: Schema,
    project: Projection,
) -> list[dict[str, Any]]:
    with database() as db:
        ensure_schema(db)
        rows = db.execute(text(statement), params).mappings().all()
        return [project(_row_dict(row)) for row in rows]


def fresh_pairing_code(db: Session) -> str:
    for _ in range(100):
        code = str(secrets.randbelow(900000) + 100000)
        if not db.execute(
            text("SELECT 1 FROM mobile_relay_desktops WHERE pairing_code = :code"),
            {"code": code},
        ).first():
            return code
    raise RuntimeError("No unused relay pairing code is available")


def desktop_belongs_to_user(
    *, user_id: int, relay_id: str, database: Database, ensure_schema: Schema,
    presence_scope: str | None = None
) -> bool:
    with database() as db:
        ensure_schema(db)
        return (
            db.execute(
                text(
                    """
                    SELECT 1 FROM mobile_relay_desktops
                    WHERE relay_id = :relay_id
                      AND mobile_user_id = :user_id
                      AND status = 'paired'
                      AND (:scope_required = 0 OR (:scope <> '' AND presence_scope = :scope))
                    """
                ),
                {"relay_id": relay_id.strip(), "user_id": int(user_id), "scope_required": int(presence_scope is not None), "scope": presence_scope or ""},
            ).first()
            is not None
        )


def desktop_public_key_for_user(
    *, user_id: int, relay_id: str, database: Database, ensure_schema: Schema,
    presence_scope: str | None = None
) -> str:
    with database() as db:
        ensure_schema(db)
        row = db.execute(
            text(
                """
                SELECT desktop_public_key FROM mobile_relay_desktops
                WHERE relay_id = :relay_id
                  AND mobile_user_id = :user_id
                  AND status = 'paired'
                  AND (:scope_required = 0 OR (:scope <> '' AND presence_scope = :scope))
                """
            ),
            {"relay_id": relay_id.strip(), "user_id": int(user_id), "scope_required": int(presence_scope is not None), "scope": presence_scope or ""},
        ).first()
    return str(row[0] or "").strip() if row else ""


def desktop_for_token(db: Session, *, relay_id: str, desktop_token: str) -> dict[str, Any] | None:
    token = (desktop_token or "").strip()
    if not token:
        return None
    row = (
        db.execute(
            text(
                """
                SELECT * FROM mobile_relay_desktops
                WHERE relay_id = :relay_id
                  AND desktop_token_hash = :token_hash
                  AND status IN ('pending', 'paired')
                """
            ),
            {"relay_id": relay_id.strip(), "token_hash": _token_hash(token)},
        )
        .mappings()
        .first()
    )
    return _row_dict(row) if row else None


def public_key_fingerprint(public_key: str) -> str:
    """公钥指纹：手机端首次配对后固定，云端换钥会被手机发现。"""
    raw = (public_key or "").strip()
    if not raw:
        return ""
    try:
        digest = hashlib.sha256(base64.b64decode(raw, validate=True)).hexdigest()
    except (ValueError, TypeError):
        return ""
    return digest[:32]


def public_desktop(data: dict[str, Any]) -> dict[str, Any]:
    capabilities = data.get("capabilities") if isinstance(data.get("capabilities"), dict) else {}
    if not isinstance(capabilities, dict):
        capabilities = {}
    public_key = str(data.get("desktop_public_key") or "").strip()
    host = str(capabilities.get("host") or "").strip()
    port = _relay_port(capabilities.get("port"))
    # First registration and legacy rows may hold an unbracketed IPv6 literal.
    if ":" in host and not host.startswith("["):
        try:
            address = IPv6Address(host)
        except ValueError:
            host = ""
        else:
            if (address.is_private or address.is_loopback) and not (
                address.is_unspecified or address.is_multicast or address.scope_id
            ):
                host = f"[{address}]"
            else:
                host = ""
    local_base_url = ""
    if port is None:
        # Do not advertise a guessed local endpoint for a legacy invalid row.
        capabilities = {k: v for k, v in capabilities.items() if k not in {"host", "port"}}
    elif host and host not in {"0.0.0.0", "::"}:
        local_base_url = f"http://{host}{f':{port}' if port > 0 else ''}"
    status = data.get("status") or "pending"
    seen = data.get("last_seen_at") or ""
    now = _utc_now()
    return {
        "relay_id": data.get("relay_id"),
        "label": data.get("desktop_label") or "XCAGI 桌面执行端",
        "device_id": data.get("device_id") or "",
        "status": status,
        "relay_base_url": data.get("relay_base_url") or "",
        "local_base_url": local_base_url,
        "paired_at": data.get("updated_at") if status == "paired" else "",
        "capabilities": capabilities,
        "last_seen_at": seen,
        "online": status == "paired"
        and _lease_cutoff(now, DESKTOP_ONLINE_LEASE_SECONDS) <= seen <= now,
        "created_at": data.get("created_at") or "",
        "updated_at": data.get("updated_at") or "",
        # 已绑定手机的账号名；供桌面端设置页展示「已连接：xxx 的手机」，与手机端「服务」文案对齐。
        "mobile_username": data.get("mobile_username") or "",
        # 端到端加密公钥与指纹；任务内容在手机与桌面间加解密，云端只见密文。
        "public_key": public_key,
        "key_fingerprint": public_key_fingerprint(public_key),
    }
