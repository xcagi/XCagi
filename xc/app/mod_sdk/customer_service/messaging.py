"""Customer messages and successful-delivery pipeline updates."""

from __future__ import annotations

from dataclasses import dataclass

from app.domain.shared_services.wechat_delivery import notice_status, send_once

from .customer_service_ports import (
    Environment,
    MessagingServices,
    Payload,
    PipelineRepository,
)
from .models import (
    ConnectedWelcomeBody,
    IntakeNoticeBody,
    WechatSendBody,
)


@dataclass(frozen=True, eq=False)
class MessagingHandlers:
    services: MessagingServices
    records: PipelineRepository
    environment: Environment

    async def user_cs_wechat_send(self, body: WechatSendBody) -> Payload:
        uid = int(body.market_user_id)
        contact = body.contact_name.strip()
        if not contact:
            return {"success": False, "error": "请确认群名称"}
        message = body.message.strip()
        if not message:
            return {"success": False, "error": "请填写消息内容"}

        def connected(doc: Payload) -> None:
            if doc.get("stage") == "idle":
                doc["stage"] = "connected"

        return send_once(
            self.records,
            self.services.get_desktop_automation_service(),
            uid,
            body.username,
            contact,
            message,
            purpose="message",
            on_sent=connected,
        )

    async def user_cs_send_connected_welcome(self, body: ConnectedWelcomeBody) -> Payload:
        maybe_send_connected_welcome = self.services.maybe_send_connected_welcome
        uid = int(body.market_user_id)
        out = maybe_send_connected_welcome(
            uid, username=body.username, contact_name=body.contact_name.strip(), force=body.force
        )
        return {"success": bool(out.get("sent")), "data": out, **notice_status(out)}

    async def user_cs_send_intake_notice(self, body: IntakeNoticeBody) -> Payload:
        maybe_send_intake_form_notice = self.services.maybe_send_intake_form_notice
        uid = int(body.market_user_id)
        out = maybe_send_intake_form_notice(
            uid,
            username=body.username,
            contact_name=body.contact_name.strip(),
            brief=body.brief.strip(),
            force=body.force,
        )
        return {"success": bool(out.get("sent")), "data": out, **notice_status(out)}
