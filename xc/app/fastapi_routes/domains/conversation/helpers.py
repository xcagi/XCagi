"""
XCAGI 前端兼容 API — AI 聊天辅助函数与数据模型。

供 xcagi_compat_chat / xcagi_compat_misc 等模块复用。
"""

from __future__ import annotations

import hashlib
import os
import re
import threading
import time
from typing import Any

from fastapi import Request

from app.application.agent_orchestrator.chat_trace import (
    attach_chat_trace_run as attach_chat_trace_run,
)
from app.application.modstore_conversation_app import (
    create_modstore_openai_client_from_request as create_modstore_openai_client_from_request,
)
from app.domain.ai.tier import runtime_context_with_tier as runtime_context_with_tier
from app.domain.app_pure.chat_reply_safety import (
    sanitize_model_chat_reply as sanitize_model_chat_reply,
)
from app.domain.context import session_excel_context
from app.domain.context.session_context import (
    planner_workflow_interrupt_reply as planner_workflow_interrupt_reply,
)
from app.domain.context.session_context import (
    runtime_context_after_workflow_interrupt as runtime_context_after_workflow_interrupt,
)
from app.fastapi_routes.domains.conversation.reply_helpers import (
    _xcagi_compat_reply_payload as _xcagi_compat_reply_payload,
)
from app.fastapi_routes.xcagi_compat_chat_models import (
    XcagiCompatChatBatchBody as XcagiCompatChatBatchBody,
)
from app.fastapi_routes.xcagi_compat_chat_models import XcagiCompatChatBody as XcagiCompatChatBody
from app.fastapi_routes.xcagi_compat_chat_models import (
    _market_connection_label as _market_connection_label,
)
from app.fastapi_routes.xcagi_compat_chat_models import (
    _model_upstream_http_exc as _model_upstream_http_exc,
)
from app.fastapi_routes.xcagi_compat_chat_models import (
    _xcagi_chat_http_exc as _xcagi_chat_http_exc,
)
from app.infrastructure.auth.db_token import effective_db_read_token
from app.infrastructure.llm.client import set_mode as set_llm_mode  # noqa: F401

_CHAT_DB_READ_GRACE_SEC = 5 * 60
_chat_db_read_grace_lock = threading.Lock()
_chat_db_read_grace_until: dict[str, float] = {}

_CHAT_DB_READ_ACTION_RE = re.compile(r"(查看|查询|检索|读取|看|浏览|导出)", re.IGNORECASE)
_CHAT_RAW_DB_SUBJECT_RE = re.compile(
    r"(数据库|数据表|表结构|schema|sql|SQL|raw|原始|全库|整库|数据库文件)",
    re.IGNORECASE,
)
_CHAT_CONTROLLED_BUSINESS_DB_RE = re.compile(
    r"(产品库|客户库|客户信息|购买单位|物料库|原材料|发货记录|出货记录|业务库)",
    re.IGNORECASE,
)
_CHAT_RAW_DB_STRONG_RE = re.compile(
    r"(原始|raw|SQL|sql|表结构|schema|全库|整库|数据表|数据库文件|导出数据库|备份数据库)",
    re.IGNORECASE,
)


def _chat_request_subject(request: Request) -> str:
    xff = str(request.headers.get("x-forwarded-for") or "").strip()
    ip = xff.split(",")[0].strip() if xff else ""
    if not ip:
        client = getattr(request, "client", None)
        ip = str(getattr(client, "host", "") or "").strip()
    if not ip:
        ip = "unknown"
    ua = str(request.headers.get("user-agent") or "").strip()
    ua_fingerprint = (
        hashlib.sha1(ua.encode("utf-8"), usedforsecurity=False).hexdigest()[:12] if ua else "na"
    )
    return f"{ip}|{ua_fingerprint}"


def _chat_db_read_grace_seconds_left(request: Request) -> int:
    now = time.time()
    subject = _chat_request_subject(request)
    with _chat_db_read_grace_lock:
        until = float(_chat_db_read_grace_until.get(subject) or 0.0)
        if until <= now:
            _chat_db_read_grace_until.pop(subject, None)
            return 0
        return int(until - now)


def _touch_chat_db_read_grace(request: Request) -> int:
    now = time.time()
    subject = _chat_request_subject(request)
    until = now + _CHAT_DB_READ_GRACE_SEC
    with _chat_db_read_grace_lock:
        _chat_db_read_grace_until[subject] = until
    return _CHAT_DB_READ_GRACE_SEC


def _message_requires_db_read_token(message: str) -> bool:
    text = str(message or "").strip()
    if not text:
        return False
    # Controlled business reads (产品库/客户库/物料库等) are normal assistant
    # capabilities and must not be blocked by the raw database token gate.
    if _CHAT_CONTROLLED_BUSINESS_DB_RE.search(text) and not _CHAT_RAW_DB_STRONG_RE.search(text):
        return False
    if not _CHAT_DB_READ_ACTION_RE.search(text):
        return False
    return bool(_CHAT_RAW_DB_SUBJECT_RE.search(text))


def _chat_read_token_required_payload(message: str) -> dict[str, Any]:
    _ = message
    return {
        "requires_token": True,
        "token_name": "DB_READ_TOKEN",
        "token_description": "一级数据库查看令牌（授权后 5 分钟内可复用）",
        "message": "该操作需要一级数据库查看令牌。请先完成一级令牌验证后重试。",
    }


def _ensure_chat_db_read_authorized(
    request: Request,
    *,
    message: str,
    provided_token: str | None,
) -> tuple[bool, dict[str, Any] | None]:
    expected = effective_db_read_token()
    if not expected:
        return True, None
    if not _message_requires_db_read_token(message):
        return True, None
    if _chat_db_read_grace_seconds_left(request) > 0:
        return True, None
    got = str(provided_token or "").strip()
    if got and got == expected:
        _touch_chat_db_read_grace(request)
        return True, None
    return False, _chat_read_token_required_payload(message)


_extract_excel_paths_from_message = session_excel_context.extract_excel_paths_from_message
_extract_excel_paths_from_context = session_excel_context.extract_excel_paths_from_context
_merge_runtime_context_with_message_paths = (
    session_excel_context.merge_runtime_context_with_message_paths
)


def _xcagi_chat_timeout_seconds() -> float:
    raw = os.environ.get("XCAGI_CHAT_TIMEOUT_SEC", "120").strip()
    try:
        v = float(raw)
        return max(5.0, min(v, 600.0))
    except ValueError:
        return 120.0


def _xcagi_stream_first_token_timeout_seconds() -> float:
    raw = os.environ.get("XCAGI_CHAT_STREAM_FIRST_TOKEN_TIMEOUT_SEC", "20").strip()
    try:
        value = float(raw)
    except ValueError:
        value = 20.0
    return max(3.0, min(value, 120.0))


def _xcagi_stream_idle_notice_seconds() -> float:
    raw = os.environ.get("XCAGI_CHAT_STREAM_IDLE_NOTICE_SEC", "5").strip()
    try:
        value = float(raw)
    except ValueError:
        value = 5.0
    return max(3.0, min(value, 60.0))


def _xcagi_chat_timeout_error_payload(timeout: float) -> dict:
    msg = f"对话处理超时（>{int(timeout)} 秒）。可缩短问题后重试，或由管理员调大环境变量 XCAGI_CHAT_TIMEOUT_SEC。"
    return {
        "success": False,
        "message": msg,
        "response": msg,
        "data": {"text": msg, "response": msg},
    }


from app.fastapi_routes.domains.conversation.stream_helpers import (
    _sse_event_line as _sse_event_line,
)
from app.fastapi_routes.domains.conversation.stream_helpers import (
    _thinking_steps_from_planner_stream_text as _thinking_steps_from_planner_stream_text,
)
from app.fastapi_routes.domains.conversation.stream_helpers import (
    _xcagi_planner_stream_bytes as _xcagi_planner_stream_bytes,
)
from app.fastapi_routes.domains.conversation.stream_helpers import (
    _xcagi_planner_stream_bytes_async as _xcagi_planner_stream_bytes_async,
)
from app.fastapi_routes.domains.conversation.stream_helpers import (
    strip_planner_stream_markers as strip_planner_stream_markers,
)
