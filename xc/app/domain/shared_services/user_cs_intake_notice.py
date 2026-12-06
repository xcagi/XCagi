"""内部客服：建联欢迎语 / 需求采集话术。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from app.utils.operational_errors import RECOVERABLE_ERRORS


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _primary_contact_name(market_user_id: int) -> str:
    from app.domain.shared_services.user_cs_pipeline import load_pipeline

    doc = load_pipeline(int(market_user_id))
    intake = doc.get("intake_form") if isinstance(doc.get("intake_form"), dict) else {}
    for key in ("company", "name"):
        if not isinstance(intake, dict):
            intake = {}
        val = str(intake.get(key) or "").strip()
        if val:
            return val
    erp = str(doc.get("erp_customer_name") or "").strip()
    if erp:
        return erp
    return str(doc.get("username") or "").strip()


def build_intake_form_notice_message(
    *,
    contact_name: str,
    form_url: str,
    brief: str = "",
) -> str:
    client = contact_name.strip() or "您好"
    lines = [
        f"{client}，您好！",
        "请填写官网需求表单，便于我们为您定制方案：",
        form_url,
        "提交后会生成审核码，请发回群内以便我们关联您的账户。",
    ]
    if brief.strip():
        lines.insert(2, f"背景：{brief.strip()[:300]}")
    return "\n".join(lines)


def _record_delivery(doc: dict[str, Any]) -> bool:
    advance = str(doc.get("stage") or "idle") in ("idle", "connected")
    changed = advance or not (doc.get("intake_form_notice_sent") and doc.get("intake_sent"))
    doc["intake_form_notice_sent"] = True
    doc["intake_sent"] = True
    if advance:
        doc["stage"] = "intake"
    return changed


def maybe_send_intake_form_notice(
    market_user_id: int,
    *,
    username: str = "",
    contact_name: str = "",
    brief: str = "",
    force: bool = False,
) -> dict[str, Any]:
    from app.domain.shared_services.user_cs_demand_form import build_intake_form_url
    from app.domain.shared_services.user_cs_pipeline import load_pipeline, mutate_pipeline

    uid = int(market_user_id)
    doc = load_pipeline(uid, username=username)
    if doc.get("intake_form_notice_sent") and not force:
        return {"sent": False, "skipped": True, "reason": "already_sent"}
    contact = (contact_name or _primary_contact_name(uid)).strip()
    if not contact:
        return {"sent": False, "error": "未找到微信群联系人"}
    form_url = build_intake_form_url(uid, brief=brief, client_name=contact)
    text = build_intake_form_notice_message(contact_name=contact, form_url=form_url, brief=brief)
    try:
        from app.desktop_automation.service import get_desktop_automation_service

        result = get_desktop_automation_service().send_wechat_message(contact, text)
        ok = result.get("success") is True and result.get("message_sent") is True
    except RECOVERABLE_ERRORS as exc:
        return {"sent": False, "error": str(exc)[:300]}
    if ok:
        mutate_pipeline(uid, _record_delivery, username=username)
    return {"sent": ok, "message": text, "form_url": form_url, "send_result": result}
