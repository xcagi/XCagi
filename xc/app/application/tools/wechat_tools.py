"""微信本机工具：通过 AI Open / 工作流接口暴露聊天列表、群聊名单与主动发送。"""

from __future__ import annotations

from typing import Any

_ACTION_META = {
    "chats": ("读取本机微信聊天列表名单（好友与群聊，按最近会话排序，只读）。未读数不是接待处理或回复状态，不据查找结果否认历史发送。", "low", True, True),
    "groups": ("读取本机微信群聊名单（群名、成员数、未读数与最近会话，只读）。未读数不是接待处理或回复状态，不证明消息已答复。", "low", True, True),
    "send": ("向本机微信接待名单内的联系人或群聊主动发送文字和/或本机附件（仅提交外发队列，不证明已发送/送达/客户收到；未核验不得重发）。", "high", False, False),
}

WECHAT_TOOLS: list[dict[str, Any]] = [
    {
        "name": "wechat_chats",
        "description": _ACTION_META["chats"][0],
        "inputSchema": {
            "type": "object",
            "properties": {
                "q": {"type": "string", "maxLength": 100, "description": "按昵称、备注、群名或 wxid 关键词筛选，留空返回全部"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 500, "description": "最多返回条数，默认 100"},
                "include_hidden": {"type": "boolean", "description": "是否包含折叠会话，默认 true"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "wechat_groups",
        "description": _ACTION_META["groups"][0],
        "inputSchema": {
            "type": "object",
            "properties": {
                "q": {"type": "string", "maxLength": 100, "description": "按群名或群 wxid 关键词筛选，留空返回全部"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 500, "description": "最多返回条数，默认 100"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "wechat_send",
        "description": _ACTION_META["send"][0],
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "maxLength": 200, "description": "微信好友昵称/备注或群名称（必须在微信接待名单内）"},
                "text": {"type": "string", "maxLength": 2000, "description": "要主动发送的文字内容；只发附件时可省略"},
                "files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "maxItems": 8,
                    "description": "本机附件绝对路径列表（最多 8 个，文件必须存在；text 与 files 至少填一项）",
                },
            },
            "required": ["target"],
            "additionalProperties": False,
        },
    },
]

_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "success": {"type": "boolean"},
        "message": {"type": "string"},
        "total": {"type": "integer"},
        "count": {"type": "integer"},
        "names": {"type": "array", "items": {"type": "string"}},
        "items": {"type": "array", "items": {"type": "object"}},
    },
    "required": ["success"],
    "additionalProperties": True,
}

WECHAT_WORKFLOW: dict[str, Any] = {
    "description": "微信本机工具（聊天列表、群聊名单、主动发送）",
    "actions": {
        action: {
            "description": desc,
            "risk": risk,
            "idempotent": idem,
            "read_only": read_only,
            "permission": "",
            "input_schema": next(t["inputSchema"] for t in WECHAT_TOOLS if t["name"] == f"wechat_{action}"),
            "output_schema": _OUTPUT_SCHEMA,
            "timeout_seconds": 30,
            "required_params": list(
                next(t["inputSchema"] for t in WECHAT_TOOLS if t["name"] == f"wechat_{action}")
                .get("required", [])
            ),
        }
        for action, (desc, risk, idem, read_only) in _ACTION_META.items()
    },
}


def run_tool_sync(action: str, params: dict[str, Any] | None, context: dict[str, Any]) -> dict[str, Any]:
    """执行微信只读名单工具；由 AI Open MCP 与工作流共用。"""
    from app.infrastructure.aiopen.principal_context import current_screen_principal
    from app.utils.deployment import is_desktop_mode

    params = dict(params or {})
    if action not in _ACTION_META:
        return {"success": False, "code": "UNKNOWN_TOOL", "message": f"未知微信工具动作：{action}"}
    if not is_desktop_mode():
        return {"success": False, "code": "DESKTOP_ONLY", "message": "微信工具仅限本机桌面端使用。"}
    if current_screen_principal() is None and not str((context or {}).get("user_id") or "").strip():
        return {"success": False, "code": "PERMISSION_DENIED", "message": "需要有效的 AI Open Key 或登录账号。"}

    if action == "send":
        from app.application.wechat_reception import enqueue_wechat_active

        target = str(params.get("target") or "").strip()
        text = str(params.get("text") or "").strip()
        raw_files = params.get("files")
        files = [str(f) for f in raw_files if str(f or "").strip()] if isinstance(raw_files, list) else []
        if not target:
            return {"success": False, "code": "INVALID_PARAMS", "message": "缺少接收人或群名称 target。"}
        if not text and not files:
            return {"success": False, "code": "INVALID_PARAMS", "message": "缺少发送内容 text 或附件 files。"}
        import hashlib
        import json

        principal = current_screen_principal()
        requester = (principal.principal_id, principal.tenant_id) if principal else (
            str(context.get("user_id") or ""), str(context.get("tenant_id") or "")
        )
        call_id = context.get("tool_call_id") or context.get("idempotency_key") or context.get("call_id")
        identity = [requester, call_id] if call_id else [
            requester, context.get("turn_id") or context.get("task_id"), target, text, files
        ]
        order = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        queued = enqueue_wechat_active(target, text, files, source="wechat_tool", requester=requester, order_id=order)
        request_id = str(queued.get("id") or "").strip()
        if not queued.get("ok") and not queued.get("reconciliation_required"):
            error = str(queued.get("error") or "提交主动发送失败")
            return {"success": False, "message_sent": False, "code": "WECHAT_SEND_REJECTED",
                    "retryable": False, "error": error, "message": error}
        replayed = queued.get("replayed") is True
        state = queued.get("delivery_state", "queued") if request_id else "unknown"
        sent = state == "sent" and replayed
        pending = state == "queued"
        unknown = not (sent or pending)
        detail = ("已核验原单渠道发送，尚未核实送达或对方确认。" if sent else
                  "仅队列受理，未核验渠道发送、送达或对方确认，请保留原回执、不要重复发送。" if pending else
                  "原发送结果待核实，请核对原回执、不要重复发送。")
        return {
            "success": not unknown, "tool": "wechat_send", "replayed": replayed,
            "queued": pending, "message_sent": sent, "delivery_state": state,
            "id": request_id, "request_id": request_id, "retryable": False,
            "execution_state": "completed" if sent else "pending" if pending else "unknown",
            "reconciliation_required": unknown,
            "delivery_evidence": {
                "queue_accepted": queued.get("ok") is True,
                "channel_sent": "verified" if sent else "unverified",
                "recipient_received": "unverified", "recipient_confirmed": "unverified",
            },
            "target": target, "files": len(files), "message": detail,
            **({"outcome": "unknown", "error": detail} if unknown else {}),
        }

    from app.application.wechat_local_db import list_chats, list_groups

    query = str(params.get("q") or "").strip()
    if len(query) > 100:
        return {"success": False, "message": "筛选关键词不能超过 100 个字符。"}
    try:
        limit = int(params.get("limit") or 100)
    except (TypeError, ValueError):
        return {"success": False, "message": "limit 需要是 1-500 的整数。"}
    if not 1 <= limit <= 500:
        return {"success": False, "message": "limit 需要是 1-500 的整数。"}

    label = "聊天列表" if action == "chats" else "群聊名单"
    try:
        if action == "chats":
            include_hidden = params.get("include_hidden") is not False
            result = list_chats(limit=limit, include_hidden=include_hidden, query=query)
        else:
            result = list_groups(limit=limit, query=query)
    except Exception as exc:  # noqa: BLE001
        return {"success": False, "code": "WECHAT_DB_ERROR", "message": f"读取微信{label}失败：{exc}"}
    if not result.get("ok"):
        code = result.get("code") or "WECHAT_DB_UNAVAILABLE"
        return {
            "success": False, "code": code, "error_code": code.lower(), "retryable": False,
            "message": str(result.get("error") or "微信本地数据库不可用"),
        }
    items = result.get("items") or []
    names = [str(item.get("name") or "") for item in items if item.get("name")]
    total = int(result.get("total") or len(items))
    return {
        "success": True,
        "tool": f"wechat_{action}",
        "total": total,
        "count": len(items),
        "names": names,
        "items": items,
        "evidence_scope": "conversation_directory_summary",
        "delivery_evidence": {
            "reception_processed": "unknown",
            "reply_generated": "unknown",
            "channel_sent": "unknown",
            "recipient_received": "unknown",
            "recipient_confirmed": "unknown",
        },
        "message": (
            f"已读取微信{label}共 {total} 条，返回 {len(items)} 条。"
            "这是会话/联系人摘要，不是接待或外发记录；未读为0不代表已回复，"
            "未匹配会话也不证明从未联系。需读取原接待或发送回执；证据不足保持待核实，不重复发送。"
        ),
    }
