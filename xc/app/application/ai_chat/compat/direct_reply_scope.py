"""Turn eligibility and ownership shared by the direct chat and Douyin channels."""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from app.application.desktop_admin_gate import local_admin_request
from app.application.workflow.multimodal_user_content import is_visual
from app.infrastructure.auth import agent_mod_scope

from .models import XcagiCompatChatBody
from .protocols import Context

MAX_DIRECT_CHARS = 512
_HISTORY_KEYS = ("_chat_history_messages", "recent_messages")
_DOUYIN_HISTORY: ContextVar[tuple[str, str, str, tuple[tuple[str, str], ...]] | None] = (
    ContextVar("direct_douyin_history", default=None)
)
_BLOCKING_CONTEXT_KEYS = (
    "agent_runtime_run_id", "attachment_upload_ids", "artifact_ids", "file_context", "kitten_analyzer",
    "expected_workflow_plan_id", "retry_of", "destructive_confirmed", "pending_approval", "excel_context", "workflow_plan_id",
)


def _bound_chat(body: XcagiCompatChatBody, context: Context) -> bool:
    """Only authenticated, revision-bound turns may replace client history with server history."""
    turn = context.get("turn_id")
    return (
        body.source in ("pro", "normal")
        and isinstance(turn, str) and bool(turn.strip())
        and bool(context.get("local_user_id") and context.get("conversation_id"))
        and type(context.get("_conversation_revision")) is int and context["_conversation_revision"] >= 0
        and bool(context.get("_conversation_input_fingerprint"))
        and context.get("_chat_history_messages") in (None, [])
        and isinstance(context.get("recent_messages", []), list)
        and context.get("idempotency_key", turn) == turn
        and context.get("session_id", context["conversation_id"]) == context["conversation_id"]
        and not context.get("multimodal_attachments")
    )


def _has_untrusted_history(context: Context) -> bool:
    return any(
        history is not None and (not isinstance(history, list) or bool(history))
        for history in (context.get(key) for key in _HISTORY_KEYS)
    )


def _trusted_local_history(context: Context, body: XcagiCompatChatBody) -> bool:
    """Local desktop primary admin history is reloaded from the server, never from caller payload."""
    if body.source in {"douyin_comment", "douyin_guest", "douyin_dm", "douyin_fan"}:
        return False
    local = context.get("_local_admin_request") is True or (context.get("local_user_id") and local_admin_request.get())
    return bool(local and agent_mod_scope.primary_admin(context))


@contextmanager
def trusted_douyin_history(
    *, conversation_id: str, turn_id: str, message: str, recent: list[dict[str, str]]
) -> Iterator[None]:
    """Scope already-verified, server-loaded owner history to this exact turn."""
    rows = tuple((item["role"], item["content"]) for item in recent)
    token = _DOUYIN_HISTORY.set((conversation_id, turn_id, message, rows))
    try:
        yield
    finally:
        _DOUYIN_HISTORY.reset(token)


def _scoped_douyin_history(body: XcagiCompatChatBody, context: Context) -> list[dict[str, str]]:
    bound = _DOUYIN_HISTORY.get()
    turn = (context.get("conversation_id"), context.get("turn_id"), body.message)
    if body.source != "douyin_dm" or bound is None or bound[:3] != turn:
        return []
    return [{"role": role, "content": content} for role, content in bound[3]]


def _management_negotiation_needs_employee(
    body: XcagiCompatChatBody, context: Context, *, history: list[dict[str, str]] | None = None,
) -> bool:
    """Route explicit company negotiations to existing runtime, never authorize a transaction."""
    if body.source not in ("normal", "pro") or not (_bound_chat(body, context) or _trusted_local_history(context, body)):
        return False

    def explicit(text):
        category = re.search(r"渠道代理|经销代理|联合方案|转介分成|合作分成|商务合作|合作条件|怎么合作|投资入股|股权投资|融资|投资|收购|买断|技术资产", text)
        proposal = re.search(r"(?:想|希望|打算|愿意|计划|要求|提出|我出|我们出|报价|反报价|洽谈|谈谈|谈判|投资多少|投多少钱|怎么合作|多少.*分成|合作意向)", text)
        counterparty = re.search(r"XCAGI|修茈|你们|贵司|贵公司|本公司|我司|我方|合作方|伙伴|合作商", text, re.I)
        return bool(category and proposal and counterparty)

    text = str(body.message or "").strip()
    # A short follow-up may refer to the preceding negotiation. Only server-loaded
    # last user turn is used to route; old assistant opinions never authorize terms.
    prior = next((item.get("content", "") for item in reversed(history or []) if item.get("role") == "user"), "")
    followup = re.search(r"(?:反报价|最低报价|底线|成交|压价|再加|再降|再便宜|我出|我们出|[0-9]+(?:[.][0-9]+)?\s*(?:万|元|%))", text) and re.search(r"(?:接受|愿意|可以吗|谈|报价|底线|成交|降|便宜|再加|我出|我们出)", text)
    if not (explicit(text) or (followup and explicit(prior))):
        return False
    from app.application.admin_control.duty_dispatch import platform_employee_actor

    return platform_employee_actor(context, interactive=True)


def _xiaox_chat(body: XcagiCompatChatBody, context: Context) -> bool:
    from app.application.agent_runtime.chat import xiaox_admin

    return (body.source or "normal") in ("normal", "pro") and xiaox_admin(context)


def _has_visual(context: Context) -> bool:
    items = context.get("multimodal_attachments")
    return isinstance(items, list) and any(map(is_visual, items))


def xiaox_text_turn(body: XcagiCompatChatBody, context: Context) -> bool:
    """Use only authenticated identity and attachment type, never message content."""
    return _xiaox_chat(body, context) and not _has_visual(context)


def direct_reply_eligible(body: XcagiCompatChatBody, context: Context) -> bool:
    """Cheap prefilter; the model still owns the final lane decision."""
    from app.application.agent_runtime.chat import is_offline
    from app.domain.task_lifecycle.execution_mode import requested_mode_from_text

    if _xiaox_chat(body, context) or is_offline(body.mode) or body.db_write_token or body.system_prompt:
        return False
    text = str(body.message or "").strip()
    if not text or len(text) > MAX_DIRECT_CHARS:
        return False
    if requested_mode_from_text(text) == "execute" or any(map(context.get, _BLOCKING_CONTEXT_KEYS)):
        return False
    if context.get("chat_approval_mode") and not (
        context["chat_approval_mode"] == "full" and context.get("turn_id") and _follow_owner(body, context)
        and (body.source != "douyin_dm" or _awaiting_follow_target(body, context, _scoped_douyin_history(body, context)))
    ):
        return False
    untrusted = _has_untrusted_history(context) and not _trusted_local_history(context, body)
    if _management_negotiation_needs_employee(body, context) or (
        not _bound_chat(body, context) and (context.get("idempotency_key") or untrusted)
    ):
        return False
    from app.domain.context.session_context import planner_workflow_interrupt_reply
    from app.domain.context.workflow_control_words import CANCEL_WORDS, CONFIRM_WORDS

    if planner_workflow_interrupt_reply(text) is not None:
        return False
    normalized = text.casefold().rstrip(" \t。.!！?？,，")
    return normalized not in CANCEL_WORDS and normalized not in CONFIRM_WORDS


def _follow_owner(body, context):
    return ((body.source or "normal") in ("normal", "pro", "douyin_dm")
            and local_admin_request.get() and agent_mod_scope.primary_admin(context))


def _awaiting_follow_target(body, context, history):
    last = history[-1] if isinstance(history, list) and history and _follow_owner(body, context) else None
    text = str(last.get("content") or "") if isinstance(last, dict) and last.get("role") == "assistant" else ""
    return text if "关注" in text and ("抖音号" in text or "抖音主页" in text) else ""
