"""软件交付包通知（微信群）。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from .wechat_delivery import send_notice


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def notify_software_delivery(
    market_user_id: int,
    *,
    username: str = "",
    force: bool = False,
) -> dict[str, Any]:
    from app.domain.shared_services.user_cs_intake_notice import _primary_contact_name
    from app.domain.shared_services.user_cs_pipeline import load_pipeline, mutate_pipeline

    uid = int(market_user_id)
    doc = load_pipeline(uid, username=username)
    if doc.get("software_delivery_sent_at") and not force:
        return {"success": True, "skipped": True, "reason": "already_sent"}
    contact = _primary_contact_name(uid)
    if not contact:
        return {"success": False, "error": "未绑定微信群联系人"}
    text = (
        f"{contact}，您好！\n"
        "您的 XCAGI 企业版安装包与登录说明已就绪，请查收群内后续消息或联系专属客服获取下载链接。"
    )
    out = send_notice(uid, username, contact, text, "software_delivery")
    if out["sent"]:
        def record(current: dict[str, Any]) -> bool:
            if current.get("software_delivery_sent_at"):
                return False
            current["software_delivery_sent_at"] = _now_iso()
            return True
        mutate_pipeline(uid, record, username=username)
    return {**out, "success": out["sent"]}
