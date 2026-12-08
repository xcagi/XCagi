"""Submit customer product issues using only the authenticated caller's session."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.application.modstore_conversation_app import create_modstore_openai_client_from_request
from app.utils.async_runtime import run_coroutine_sync
from app.utils.operational_errors import BOUNDARY_ERRORS, RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)


def client_issue_reply(receipt: dict | None) -> str:
    if not receipt:
        return ""
    from app.application.client_product_issue_intake import market_ticket_followup_reply

    if followup := market_ticket_followup_reply(receipt):
        return followup
    if "issue_description" in (receipt.get("missing_evidence") or []):
        return "你要登记哪个软件功能或使用反馈？请说说想改的内容或遇到的情况，我会据此受理，不用固定格式。"
    shots = receipt.get("screenshots") or {}
    attachment = "本次诊断附件保存尚未确认，请在原工单继续补报。"
    if receipt.get("support_bundle_saved") is True and receipt.get("support_bundle_sha256"):
        attachment = f"支持包 SHA256：{receipt['support_bundle_sha256']}。"
        if shots:
            attachment += f"支持包已附截图 {shots.get('included')}/{shots.get('selected')} 张。"
    replies: dict[str, str] = {
        "RECEIVED": f"产品问题已受理，市场工单：{receipt.get('owner_ticket_no')}。请在原工单补充期望、实际及诊断证据，供后续复现核验。",
        "ROUTED": f"产品问题已登记，Work Order：{receipt.get('work_order_id')}，市场工单：{receipt.get('owner_ticket_no')}。{attachment}",
        "NEEDS_MORE_EVIDENCE": (
            "这看起来是产品缺陷上报，但还缺少必要信息，暂未自动建单。"
            "请用自己的话补充期望和实际表现，不用固定格式。"
            "（若只是使用咨询，请再发一次，我会直接回答。）"
        ),
        "OWNER_ROUTE_UNAVAILABLE": "暂时无法确认受理结果。请先查看客服工单列表，避免重复提交；登录失效时请重新登录。",
        "not_confirmed": "目前无法以足够把握确认是产品缺陷，因此没有自动建单。",
    }
    return replies.get(str(receipt.get("state") or ""), "")


async def classify_and_submit_client_issue(
    request,
    runtime_context,
    message,
    reply,
    client=None,
    *,
    guide_unavailable: bool = True,
):
    """Classify the original report and submit it through the authorized market intake."""
    from app.application import client_product_issue_intake as intake

    message = intake.report_message_with_context(message, runtime_context)
    if not intake.looks_like_issue_report(message):
        return None

    def _unavailable():
        return {"state": "NEEDS_MORE_EVIDENCE"} if guide_unavailable else None

    triage = intake.classify_explicit_report(message)
    if triage is None:
        if client is None:
            try:
                client = create_modstore_openai_client_from_request(request)
            except BOUNDARY_ERRORS:
                logger.warning("client issue classifier unavailable", exc_info=True)
                return _unavailable()
        try:
            from app.infrastructure.llm.model_admission import model_rate_limit_scope

            with model_rate_limit_scope(runtime_context):
                triage = await asyncio.to_thread(intake.classify_report, client, message, reply)
        except BOUNDARY_ERRORS:
            # 分类器是外部 LLM 边界：任何意外异常都必须退化成「引导补齐证据」，
            # 既不能让缺陷被静默吃掉，也不能把对话打成 500。
            logger.warning("client issue classification raised", exc_info=True)
            return _unavailable()
    if triage is None:
        return _unavailable()
    if str(triage.get("type") or "") == "usage_question":
        return None
    if str(triage.get("type") or "") != "product_defect":
        return _unavailable()
    if "issue_description" in (triage.get("missing_evidence") or []):
        return {
            "state": "NEEDS_MORE_EVIDENCE",
            "missing_evidence": ["issue_description"],
        }
    try:
        return await intake.submit_product_issue(
            request=request,
            tenant_id=runtime_context.get("tenant_id"),
            customer_message=message,
            triage=triage,
            attachments=runtime_context.get("multimodal_attachments"),
        )
    except RECOVERABLE_ERRORS:
        logger.warning("client product issue intake failed", exc_info=True)
        return {"state": "OWNER_ROUTE_UNAVAILABLE"}


def submit_client_product_issue(message: str, context: dict[str, Any]) -> dict[str, Any]:
    from starlette.requests import Request

    from app.application.client_product_issue_intake import (
        looks_like_issue_report,
        report_message_with_context,
    )
    from app.db import HostSessionLocal
    from app.db.models.user import Session as UserSession
    from app.infrastructure.auth.agent_mod_scope import AgentModAuthorizationError, _bound_actor
    from app.infrastructure.tenant_scope import tenant_scope

    try:
        actor = _bound_actor(context)
        tenant_id = int(context.get("tenant_id") or 0)
        if tenant_id <= 0 or int(actor.tenant_id or 0) != tenant_id:
            raise AgentModAuthorizationError("tenant mismatch")
        # 续办式请求（「继续提交原来的工单」）自身不含问题描述，先用本会话的
        # 用户原话补齐，与聊天流入口保持同一套判定。
        message = report_message_with_context(message, context)
        if not looks_like_issue_report(message):
            return {"success": False, "message": "原始请求未明确提出产品问题，未提交工单。"}
        with HostSessionLocal() as db:
            session = db.get(UserSession, context["_actor_authorization"]["session_row_id"])
            session_id = str(session.session_id or "") if session is not None else ""
        if not session_id:
            raise AgentModAuthorizationError("session unavailable")
    except (AgentModAuthorizationError, AttributeError, KeyError, TypeError, ValueError):
        return {
            "success": False,
            "message": "需要有效的企业登录身份",
            "error_code": "tool_identity_required",
        }
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/ai/chat",
            "headers": [(b"x-session-id", session_id.encode())],
        }
    )
    with tenant_scope(tenant_id):
        receipt = run_coroutine_sync(
            classify_and_submit_client_issue(request, context, message, "")
        )
    if receipt is None:
        return {"success": False, "message": "无法确认这是产品问题，未提交工单。"}
    text = client_issue_reply(receipt)
    state = receipt.get("state")
    if state in {"NEEDS_MORE_EVIDENCE", "not_confirmed"}:
        return {
            "success": False,
            "message": text,
            "execution_state": "waiting_input",
            "needs_user_input": True,
            "data": {"state": state},
        }
    if (
        not text
        or state == "OWNER_ROUTE_UNAVAILABLE"
        or not str(receipt.get("owner_ticket_no") or "").strip()
        or (state == "ROUTED" and not str(receipt.get("work_order_id") or "").strip())
    ):
        text = client_issue_reply({"state": "OWNER_ROUTE_UNAVAILABLE"})
        return {
            "success": False,
            "message": text,
            "outcome": "unknown",
            "retryable": False,
            "reconciliation_required": True,
        }
    return {
        "success": True,
        "message": text,
        "response": text,
        "data": {
            "state": receipt.get("state"),
            "work_order_id": receipt.get("work_order_id"),
            "owner_ticket_no": receipt.get("owner_ticket_no"),
        },
    }
