"""
XCAGI 前端兼容 API — 会话管理路由（历史对话列表 / 消息持久化）。
"""

from __future__ import annotations

import logging
import re
import threading
import time
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Body, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from app.application.task_conversation_store import (
    ConversationRevisionError,
    durable_user_id,
    task_conversation_store,
)
from app.request_active_mod_ctx import (
    get_request_active_mod_id,
    normalize_active_mod_id,
)
from app.utils.operational_errors import RECOVERABLE_ERRORS

router = APIRouter(tags=["xcagi-compat"])
logger = logging.getLogger(__name__)

_XCAGI_CONVERSATION_MAX_SESSIONS = 200
_conversation_lock = threading.Lock()
_xcagi_user_sessions: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}


def _xcagi_resolve_session_scope(
    user_id: Any,
    explicit_mod_id: Any = None,
) -> tuple[str, str]:
    uid = str(user_id or "default").strip() or "default"
    mod = normalize_active_mod_id(explicit_mod_id) if explicit_mod_id else ""
    if durable_user_id(uid) is not None:
        selected = get_request_active_mod_id() or ""
        if mod and mod != selected:
            raise HTTPException(status_code=403, detail="会话 Mod 与授权范围不一致")
        return (uid, selected)
    if not mod:
        try:
            mod = get_request_active_mod_id() or ""
        except RECOVERABLE_ERRORS:
            mod = ""
    return (uid, mod)


def _xcagi_request_identity(request: Request, explicit_user_id: Any) -> tuple[str, dict]:
    from app.infrastructure.auth.conversation_scope import verified_conversation_identity
    from app.infrastructure.auth.dependencies import get_logged_in_user, resolve_session_user

    if request.headers.get("x-xcagi-active-mod-id", "").strip() or get_request_active_mod_id():
        return verified_conversation_identity(request, get_logged_in_user(request))
    try:
        user = resolve_session_user(request)
    except RECOVERABLE_ERRORS:
        user = None
    if user is not None and durable_user_id(getattr(user, "id", None)) is not None:
        if not getattr(user, "is_active", True):
            raise HTTPException(status_code=403, detail="账户已被禁用")
        return verified_conversation_identity(request, user)
    fallback = str(explicit_user_id or "default").strip() or "default"
    if durable_user_id(fallback) is not None:
        fallback = f"legacy:{fallback}"
    return fallback, {}


def _xcagi_request_user_id(request: Request, explicit_user_id: Any) -> str:
    return _xcagi_request_identity(request, explicit_user_id)[0]


def _xcagi_strip_html(text: str) -> str:
    s = str(text or "")
    return re.sub(r"<[^>]+>", "", s)


def _xcagi_iso_from_ts(ts: float) -> str:
    return (
        datetime.fromtimestamp(float(ts), tz=UTC)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _xcagi_normalize_chat_role(role: Any) -> str:
    r = str(role or "user").strip().lower()
    if r in ("assistant", "model"):
        return "ai"
    if r in ("user", "ai", "task"):
        return r
    return "ai"


def _xcagi_title_from_messages(msgs: list[dict]) -> str | None:
    for m in msgs:
        if m.get("role") != "user":
            continue
        t = _xcagi_strip_html(str(m.get("content") or "")).strip()
        if not t:
            continue
        return (t[:48] + "…") if len(t) > 48 else t
    return None


def _xcagi_summary_from_messages(msgs: list[dict]) -> str:
    if not msgs:
        return ""
    c = str(msgs[-1].get("content") or "")
    t = _xcagi_strip_html(c).strip().replace("\n", " ")
    if len(t) > 120:
        return t[:120] + "…"
    return t


def _xcagi_evict_oldest_session_if_needed(
    user_bucket: dict[str, dict[str, Any]], new_sid: str
) -> None:
    if new_sid in user_bucket or len(user_bucket) < _XCAGI_CONVERSATION_MAX_SESSIONS:
        return
    oldest_sid = min(
        user_bucket.keys(), key=lambda k: float(user_bucket[k].get("updated_ts") or 0.0)
    )
    user_bucket.pop(oldest_sid, None)


@router.post("/conversations/message")
def conversations_save_message(
    request: Request,
    body: dict = Body(default_factory=dict),
) -> dict:
    from app.neuro_bus.route_event_publisher import (
        publish_simple_event,
    )

    session_id = str(body.get("session_id") or "").strip()
    role = _xcagi_normalize_chat_role(body.get("role"))
    content = str(body.get("content") or "")
    client_message_id = str(body.get("client_message_id") or "")
    if client_message_id and not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9:_-]{0,127}", client_message_id
    ):
        raise HTTPException(status_code=422, detail="invalid client_message_id")
    if not session_id or not content.strip():
        return {"success": True, "saved": False, "message": "empty session_id or content"}

    resolved_user_id = _xcagi_request_user_id(request, body.get("user_id"))
    scope = _xcagi_resolve_session_scope(resolved_user_id, body.get("mod_id"))
    user_id, mod_id = scope

    numeric_user_id = durable_user_id(user_id)
    if numeric_user_id is not None:
        expected_revision = body.get("expected_revision", 0)
        if type(expected_revision) is not int or expected_revision < 0:
            raise HTTPException(status_code=422, detail="invalid expected_revision")
        try:
            message_id = task_conversation_store.save_message(
                session_id=session_id,
                user_id=numeric_user_id,
                role=role,
                content=content,
                intent=str(body.get("intent") or ""),
                metadata=str(body.get("metadata") or ""),
                client_message_id=client_message_id,
                expected_revision=expected_revision,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail="无权保存该消息。") from exc
        except ConversationRevisionError as exc:
            raise HTTPException(status_code=409, detail="会话已变更，请重新读取历史记录") from exc
        except ValueError as exc:
            raise HTTPException(
                status_code=409, detail="消息标识与原消息不匹配，请核对原记录"
            ) from exc
        publish_simple_event(
            "conversation.message.saved",
            {
                "session_id": session_id,
                "user_id": user_id,
                "mod_id": mod_id,
                "role": role,
                "message_length": len(content),
                "durable": True,
            },
            domain="conversation",
        )
        return {
            "success": True,
            "saved": True,
            "message_id": message_id,
            "client_message_id": client_message_id,
            "revision": expected_revision,
            "mod_id": mod_id,
            "durable": True,
        }

    now = time.time()
    msg = {
        "role": role,
        "content": content,
        "timestamp": _xcagi_iso_from_ts(now),
        "client_message_id": client_message_id,
    }

    with _conversation_lock:
        user_bucket = _xcagi_user_sessions.setdefault(scope, {})
        is_new = session_id not in user_bucket
        if is_new:
            _xcagi_evict_oldest_session_if_needed(user_bucket, session_id)
        rec = user_bucket.get(session_id)
        if rec is None:
            rec = {"messages": [], "created_ts": now, "updated_ts": now}
            user_bucket[session_id] = rec
        if client_message_id:
            for prior in rec["messages"]:
                if prior.get("client_message_id") == client_message_id:
                    if prior.get("role") != role or prior.get("content") != content:
                        raise HTTPException(
                            status_code=409, detail="消息标识与原消息不匹配，请核对原记录"
                        )
                    return {"success": True, "saved": True, "durable": False, "mod_id": mod_id}
        rec["messages"].append(msg)
        rec["updated_ts"] = now

    publish_simple_event(
        "conversation.message.saved",
        {
            "session_id": session_id,
            "user_id": user_id,
            "mod_id": mod_id,
            "role": role,
            "message_length": len(content),
            "is_new_session": is_new,
        },
        domain="conversation",
    )

    return {"success": True, "saved": True, "durable": False, "mod_id": mod_id}


@router.get("/conversations/sessions")
def conversations_sessions_list(
    request: Request,
    limit: int = Query(default=50, ge=1, le=500),
    user_id: str = Query(default="default"),
    mod_id: str = Query(default=""),
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> dict:
    resolved_user_id = _xcagi_request_user_id(request, user_id)
    scope = _xcagi_resolve_session_scope(resolved_user_id, mod_id)
    numeric_user_id = durable_user_id(scope[0])
    if numeric_user_id is not None:
        page = task_conversation_store.list_sessions(
            user_id=numeric_user_id,
            limit=int(limit) + 1,
            offset=offset,
        )
        from app.application.ai_chat.conversation_history import apply_history_fault

        return apply_history_fault(
            {
                "success": True,
                "mod_id": scope[1],
                "sessions": page[: int(limit)],
                "has_more": len(page) > int(limit),
                "next_offset": offset + min(len(page), int(limit)),
            }
        )
    with _conversation_lock:
        user_bucket = dict(_xcagi_user_sessions.get(scope) or {})
    rows: list[tuple[float, dict[str, Any]]] = []
    for sid, rec in user_bucket.items():
        msgs = list(rec.get("messages") or [])
        title = _xcagi_title_from_messages(msgs)
        uts = float(rec.get("updated_ts") or 0.0)
        rows.append(
            (
                uts,
                {
                    "session_id": sid,
                    "title": title,
                    "summary": _xcagi_summary_from_messages(msgs),
                    "message_count": len(msgs),
                    "mod_id": scope[1],
                    "created_at": _xcagi_iso_from_ts(float(rec.get("created_ts") or 0.0)),
                    "last_message_at": _xcagi_iso_from_ts(uts),
                },
            )
        )
    rows.sort(key=lambda x: x[0], reverse=True)
    return {
        "success": True,
        "mod_id": scope[1],
        "sessions": [r[1] for r in rows[offset : offset + int(limit)]],
        "has_more": len(rows) > offset + int(limit),
        "next_offset": offset + min(max(0, len(rows) - offset), int(limit)),
    }


@router.post("/conversations/sessions/clear")
def conversations_sessions_clear(
    request: Request,
    body: dict = Body(default_factory=dict),
) -> dict:
    payload = body or {}
    resolved_user_id = _xcagi_request_user_id(request, payload.get("user_id"))
    scope = _xcagi_resolve_session_scope(resolved_user_id, payload.get("mod_id"))
    clear_all_mods = bool(payload.get("all_mods") or payload.get("all"))
    numeric_user_id = durable_user_id(scope[0])
    if numeric_user_id is not None:
        deleted = task_conversation_store.clear_sessions(user_id=numeric_user_id)
        return {
            "success": True,
            "deleted": deleted,
            "mod_id": scope[1],
            "all_mods": clear_all_mods,
            "message": "ok",
        }
    with _conversation_lock:
        if clear_all_mods:
            target_scopes = [key for key in list(_xcagi_user_sessions.keys()) if key[0] == scope[0]]
            deleted = 0
            for key in target_scopes:
                removed = _xcagi_user_sessions.pop(key, None)
                if isinstance(removed, dict):
                    deleted += len(removed)
        else:
            removed = _xcagi_user_sessions.pop(scope, None)
            deleted = len(removed) if isinstance(removed, dict) else 0
    return {
        "success": True,
        "deleted": deleted,
        "mod_id": scope[1],
        "all_mods": clear_all_mods,
        "message": "ok",
    }


@router.post("/ai/conversation/new")
def ai_conversation_new(body: dict = Body(default_factory=dict)) -> dict:
    sid = str(body.get("session_id") or "").strip() or uuid.uuid4().hex
    return {"success": True, "data": {"session_id": sid}}


@router.get("/conversations/active")
def conversations_active(request: Request) -> dict:
    """Reopen the conversation this owner last finished."""
    from app.application.ai_chat.active_conversation import active_conversation_for
    from app.fastapi_routes.domains.agent.route_support import request_runtime_context

    context = request_runtime_context(request, {})
    conversation_id = active_conversation_for(
        context.get("local_user_id") or context.get("actor_id") or context.get("user_id"),
        tenant_id=str(context.get("tenant_id") or ""),
        mod_id=str(context.get("mod_id") or ""),
    )
    return {"success": True, "conversation_id": conversation_id}


@router.get("/conversations/{conversation_id}")
def conversations_get(
    request: Request,
    conversation_id: str,
    user_id: str = Query(default="default"),
    mod_id: str = Query(default=""),
    limit: int = Query(default=50, ge=1, le=200),
    before_id: int | None = Query(default=None, ge=1),
    turn_id: str | None = Query(default=None, max_length=256),
) -> dict:
    cid = (conversation_id or "").strip()
    resolved_user_id, verified_scope = _xcagi_request_identity(request, user_id)
    scope = _xcagi_resolve_session_scope(resolved_user_id, mod_id)
    numeric_user_id = durable_user_id(scope[0])
    if numeric_user_id is not None:
        from app.application.ai_chat.conversation_history import apply_history_fault

        return apply_history_fault(
            task_conversation_store.get_history(
                session_id=cid,
                user_id=numeric_user_id,
                mod_id=verified_scope.get("mod_id") or "",
                tenant_id=verified_scope.get("tenant_id") or "",
                limit=limit,
                before_id=before_id,
                turn_id=turn_id,
            )
        )
    with _conversation_lock:
        rec = (_xcagi_user_sessions.get(scope) or {}).get(cid)
        if rec is None and not scope[1]:
            for key, bucket in _xcagi_user_sessions.items():
                if key[0] != scope[0]:
                    continue
                if cid in bucket:
                    rec = bucket[cid]
                    break
        msgs = [dict(m) for m in list((rec or {}).get("messages") or [])]
        title = _xcagi_title_from_messages(msgs) if rec else None
    from app.application.ai_chat.conversation_history import apply_history_fault

    return apply_history_fault(
        {
            "success": True,
            "id": cid,
            "title": title,
            "mod_id": scope[1],
            "messages": msgs,
            "metadata": {},
        }
    )


@router.delete("/conversations/{conversation_id}")
def conversations_delete(
    request: Request,
    conversation_id: str,
    user_id: str = Query(default="default"),
    mod_id: str = Query(default=""),
) -> dict:
    """删除会话；幂等返回成功，避免客户端在已删除会话上重复操作时报错。"""
    cid = str(conversation_id or "").strip()
    resolved_user_id = _xcagi_request_user_id(request, user_id)
    scope = _xcagi_resolve_session_scope(resolved_user_id, mod_id)
    numeric_user_id = durable_user_id(scope[0])
    if numeric_user_id is not None:
        deleted = task_conversation_store.delete_session(
            session_id=cid,
            user_id=numeric_user_id,
        )
    else:
        deleted = False
        with _conversation_lock:
            bucket = _xcagi_user_sessions.get(scope)
            if bucket is not None and cid in bucket:
                bucket.pop(cid, None)
                if not bucket:
                    _xcagi_user_sessions.pop(scope, None)
                deleted = True
            elif not scope[1]:
                for key, candidate in list(_xcagi_user_sessions.items()):
                    if key[0] != scope[0] or cid not in candidate:
                        continue
                    candidate.pop(cid, None)
                    if not candidate:
                        _xcagi_user_sessions.pop(key, None)
                    deleted = True
                    break
    return {
        "success": True,
        "deleted": deleted,
        "id": cid,
        "mod_id": scope[1],
    }


@router.delete("/conversations/{conversation_id}/messages/{message_id}", response_model=None)
@router.post("/conversations/{conversation_id}/messages/{message_id}/recall", response_model=None)
def conversations_delete_message(
    request: Request,
    conversation_id: str,
    message_id: int,
    user_id: str = Query(default="default"),
    mod_id: str = Query(default=""),
) -> dict | JSONResponse:
    """撤回一段对话，并撤销该范围内已核实的可逆业务操作。"""
    from app.application.chat_recall import recall_messages
    from app.application.elt.errors import EltError
    from app.infrastructure.auth.agent_principal import require_agent_principal
    from app.infrastructure.auth.dependencies import require_permission

    cid = str(conversation_id or "").strip()
    scope = _xcagi_resolve_session_scope(_xcagi_request_user_id(request, user_id), mod_id)
    numeric_user_id = durable_user_id(scope[0])
    if numeric_user_id is None:
        return JSONResponse(
            {"success": False, "message": "请先登录后再访问会话。"}, status_code=401
        )
    principal = require_agent_principal(request, x_user_id=None)
    if principal.user_id != str(numeric_user_id):
        raise HTTPException(status_code=403, detail="会话归属与登录用户不一致")

    def authorize_rollback() -> None:
        actor = require_permission("elt.rollback")(request)
        if getattr(actor, "id", None) != numeric_user_id:
            raise PermissionError("业务撤回权限与会话用户不一致")

    try:
        return recall_messages(
            session_id=cid,
            user_id=numeric_user_id,
            message_id=int(message_id),
            tenant_id=str(principal.tenant_id or ""),
            mod_id=scope[1],
            business_confirmed=request.method == "POST",
            require_rollback_permission=authorize_rollback,
        )
    except PermissionError:
        return JSONResponse({"success": False, "message": "无权撤回该消息。"}, status_code=403)
    except ConversationRevisionError as exc:
        return JSONResponse({"success": False, "message": str(exc)}, status_code=409)
    except EltError as exc:
        logger.info("conversation business rollback: %s", exc.code)
        return JSONResponse(
            {"success": False, "message": f"{exc.message.rstrip('。')}。会话记录已保留。"},
            status_code=exc.status_code,
        )
    except RECOVERABLE_ERRORS as exc:
        logger.error("conversations delete message: %s", exc)
        return JSONResponse({"success": False, "message": "撤回消息失败"}, status_code=500)


@router.get("/conversations/turns/{turn_id}/reconcile")
def conversations_turn_reconcile(
    request: Request,
    turn_id: str,
    user_id: str = Query(default="default"),
    mod_id: str = Query(default=""),
) -> dict:
    """按本轮幂等键核对工具写入状态，供失败卡片「核对写入状态」使用。"""
    from app.application.agent_orchestrator.tool_permission import reconcile_turn_effect
    from app.fastapi_routes.domains.agent.route_support import request_runtime_context

    _xcagi_request_user_id(request, user_id)
    context = request_runtime_context(request, {})
    try:
        effect = reconcile_turn_effect(
            tenant_id=str(context.get("tenant_id") or ""),
            idempotency_key=str(turn_id or "").strip(),
        )
    except RECOVERABLE_ERRORS as exc:
        logger.error("conversations turn reconcile: %s", exc)
        raise HTTPException(status_code=500, detail="核对结果失败") from exc
    return {
        "success": True,
        "execution": {
            "idempotency_key": str(turn_id or "").strip(),
            "intent": "chat_turn",
            **effect,
        },
    }


@router.post("/conversations/{conversation_id}/messages")
def conversations_post_message(
    request: Request,
    conversation_id: str,
    body: dict = Body(default_factory=dict),
) -> dict:
    """会话消息写入（兼容探测/旧客户端 POST …/messages，避免仅 GET 导致 405）。"""
    payload = dict(body or {})
    payload["session_id"] = (
        str(conversation_id or "").strip() or str(payload.get("session_id") or "").strip()
    )
    if not str(payload.get("content") or "").strip():
        # 兼容 message / text 字段
        for key in ("message", "text", "query"):
            raw = str(payload.get(key) or "").strip()
            if raw:
                payload["content"] = raw
                break
    if not payload.get("role"):
        payload["role"] = "user"
    return conversations_save_message(request, payload)
