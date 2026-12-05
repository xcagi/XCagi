"""Ecosystem, workflow, and account-entitlement sync appliers."""

from __future__ import annotations

import logging
import sys
from typing import Any

logger = logging.getLogger(__name__)


def _facade() -> Any:
    return sys.modules["app.domain.shared_services.xcmax_sync_service"]


@_facade().register_entity_applier("ecosystem")
def _apply_ecosystem(item: dict[str, Any]) -> str | None:
    """智能生态配置变更：记录生态组件启停状态（写入 sync_meta 供前端查询）。"""
    payload = item.get("payload") or {}
    try:
        import sqlite3 as _sqlite3

        from app.db.xcmax_sync import _resolve_db_path

        conn = _sqlite3.connect(str(_resolve_db_path()))
        key = f"ecosystem:{item.get('entity_id', 'default')}"
        conn.execute(
            "INSERT OR REPLACE INTO sync_meta (key, value) VALUES (?, ?)",
            (key, _facade().json.dumps(payload, ensure_ascii=False, default=str)),
        )
        conn.commit()
        conn.close()
    except _facade().RECOVERABLE_ERRORS as exc:
        _facade().logger.debug("apply_ecosystem non-fatal: %s", exc)
        return type(exc).__name__


@_facade().register_entity_applier("workflow_employee")
def _apply_workflow_employee(item: dict[str, Any]) -> str | None:
    """员工工作流节点变更：更新本地 Mod manifest 的 workflow_employees 状态快照。"""
    payload = item.get("payload") or {}
    operation = item.get("operation", "sync")
    employee_id = str(payload.get("employee_id") or item.get("entity_id") or "").strip()
    if not employee_id:
        return "Missing employee identity"
    try:
        import sqlite3 as _sqlite3

        from app.db.xcmax_sync import _resolve_db_path

        conn = _sqlite3.connect(str(_resolve_db_path()))
        key = f"workflow_employee:{employee_id}"
        if operation == "delete":
            conn.execute("DELETE FROM sync_meta WHERE key=?", (key,))
        else:
            conn.execute(
                "INSERT OR REPLACE INTO sync_meta (key, value) VALUES (?, ?)",
                (key, _facade().json.dumps(payload, ensure_ascii=False, default=str)),
            )
        conn.commit()
        conn.close()
    except _facade().RECOVERABLE_ERRORS as exc:
        _facade().logger.debug("apply_workflow_employee non-fatal: %s", exc)
        return type(exc).__name__


def _sync_payload_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    result: list[str] = []
    for item in value:
        text = str(item or "").strip()
        if text and text not in result:
            result.append(text)
    return result


@_facade().register_entity_applier("account_entitlements")
def _apply_account_entitlements(item: dict[str, Any]) -> str | None:
    """账号权益快照：写入 sync_meta，并同步本地 User 核心权益字段。

    管理端强制推送的是一次完整快照，企业端收到后即使暂时没有市场 API，也能从本地
    User 表和 sync_meta 读到账号等级、行业、绑定 Mod、余额等状态。
    """
    payload = item.get("payload") or {}
    if not isinstance(payload, dict):
        return "Invalid entitlement payload"
    entity_id = str(payload.get("market_user_id") or item.get("entity_id") or "").strip()
    if not entity_id:
        return "Missing market identity"
    raw_profile = payload.get("profile")
    profile: dict[str, Any] = dict(raw_profile) if isinstance(raw_profile, dict) else {}
    username = str(payload.get("username") or profile.get("username") or "").strip()
    if not username:
        return "Missing account identity"
    try:
        stored_payload = {
            **payload,
            "market_user_id": entity_id,
            "mod_ids": _facade()._sync_payload_list(payload.get("mod_ids")),
        }
        from app.db.models.user import User
        from app.db.session import get_db

        if not isinstance(profile, dict):
            profile = {}
        tier = str(profile.get("tier") or payload.get("tier") or "").strip().lower()
        if tier not in {"personal", "enterprise", "admin"}:
            tier = "enterprise" if bool(payload.get("is_enterprise")) else "personal"
        industry_id = str(
            profile.get("industry_id") or payload.get("industry_id") or "通用"
        ).strip()
        account_tier = str(profile.get("account_tier") or "").strip() or None
        budget_range = str(profile.get("budget_range") or "").strip() or None
        entitled_industries = _facade()._sync_payload_list(profile.get("entitled_industries"))
        if industry_id and industry_id not in entitled_industries:
            entitled_industries.append(industry_id)
        with get_db() as db:
            user = db.query(User).filter(User.username == username).first()
            if user is None:
                user = User(username=username, password="", role="user")
                db.add(user)
                db.flush()
            user.tier = tier
            user.industry_id = industry_id or "通用"
            user.account_tier = account_tier if tier == "enterprise" else None
            user.budget_range = budget_range
            user.entitled_industries = entitled_industries or [user.industry_id]
            if payload.get("email"):
                user.email = str(payload.get("email") or "").strip()
            db.commit()
        _facade()._write_sync_meta(f"account_entitlements:{entity_id}", stored_payload)
        _facade()._write_sync_meta(f"account_entitlements:username:{username}", stored_payload)
    except _facade().RECOVERABLE_ERRORS as exc:
        _facade().logger.warning(
            "apply_account_entitlements failed user=%s id=%s: %s",
            username,
            entity_id,
            exc,
        )
        return type(exc).__name__
