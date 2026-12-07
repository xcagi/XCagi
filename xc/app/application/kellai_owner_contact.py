"""Bind the current enterprise owner's life to a provider-authenticated reply sender."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from contextlib import contextmanager
from time import time

from app.domain.shared_services.kellai_binding_store import owner_contact_state

_ADDRESS = re.compile(r"chatwoot:[0-9a-f]{16}:[1-9][0-9]*:[1-9][0-9]*:[1-9][0-9]*")
_PROVIDER_ID = re.compile(r"[1-9][0-9]{0,18}")


def _deny(reason, code=403):
    from app.application import kellai_binding_app_service as binding

    raise binding.KellaiAuthorizationError(reason, code)


def _owner_identity(context):
    from app.application import kellai_binding_app_service as binding
    from app.application.tenant_workspace_prefs import workspace_life_identity
    from app.infrastructure.auth.agent_mod_scope import AgentModAuthorizationError

    try:
        ticket = binding.scoped_connection(context=context, scope="customer_conversations.read")
    except AgentModAuthorizationError:
        _deny("需要有效的企业主人会话")
    try:
        identity = workspace_life_identity(ticket["xcmax_user_id"])
    except ValueError:
        _deny("企业主人或小 C 身份已变化")
    if (
        not identity
        or identity["owner_user_id"] != ticket["xcmax_user_id"]
        or not identity.get("tenant_id")
        or not identity.get("life_id")
        or str(identity["tenant_id"]) != str(ticket["xcmax_tenant_id"])
    ):
        _deny("仅企业主人可绑定自己的通讯身份")
    return ticket, {
        "user_id": str(identity["owner_user_id"]),
        "tenant_id": str(identity["tenant_id"]),
        "life_id": str(identity["life_id"]),
        "connection_id": ticket["connection_id"],
    }


def read_owner_reply(context, request_id, provider_id):
    from app.infrastructure.kellai_client import KellaiRequestError, request_kellai

    if (
        not isinstance(request_id, str)
        or not re.fullmatch(r"[a-zA-Z0-9_-]{12,128}", request_id)
        or type(provider_id) is not int
        or not _PROVIDER_ID.fullmatch(str(provider_id))
    ):
        _deny("原请求或入站消息编号无效", 422)
    ticket, _ = _owner_identity(context)
    try:
        reply = request_kellai(
            f"messages/requests/{request_id}/provider-reply?message_id={provider_id}", ticket
        ).get("data")
    except KellaiRequestError as exc:
        _deny("无法从原渠道核对主人回复", exc.status_code)
    if (
        not isinstance(reply, dict)
        or reply.get("source") != "chatwoot_api"
        or reply.get("direction") != "inbound"
        or reply.get("channel_type") != "chatwoot"
        or reply.get("request_id") != request_id
        or reply.get("provider_message_id") != str(provider_id)
        or not isinstance(reply.get("provider_contact_id"), str)
        or not _PROVIDER_ID.fullmatch(reply["provider_contact_id"])
        or not isinstance(reply.get("content"), str)
    ):
        _deny("回复缺少可核验的原消息或发件人", 409)
    address = ":".join(
        str(reply.get(key) or "")
        for key in ("channel_type", "gateway_id", "account_id", "inbox_id", "conversation_id")
    )
    if reply.get("contact_id") != address or not _ADDRESS.fullmatch(address):
        _deny("回复渠道与账号范围不一致", 409)
    return reply


def begin_owner_contact(context, run_id, step_id):
    from app.application import kellai_binding_app_service as binding
    from app.application.agent_orchestrator.result_verification import _binding_valid
    from app.application.agent_orchestrator.run_repository import get_agent_run_repository
    from app.application.agent_orchestrator.verification_kellai import original_delivery_receipt
    from app.application.tools.kellai import delivery_request_id

    ticket, identity = _owner_identity(context)
    run = get_agent_run_repository().get(run_id)
    if (
        not run
        or run.user_id != identity["user_id"]
        or str((run.metadata.get("runtime_context") or {}).get("tenant_id"))
        != identity["tenant_id"]
    ):
        _deny("未找到当前账号的原发送任务", 404)
    calls = [
        c
        for c in run.tool_calls
        if c.step_id == step_id and (c.tool_id, c.action) == ("kellai", "send")
    ]
    if len(calls) != 1:
        _deny("需要唯一的原审批发送记录", 409)
    call = calls[0]
    frozen = call.metadata.get("verification_contract") or {}
    origin = frozen.get("kellai_delivery_origin") or {}
    step = next((row for row in run.steps if row.step_id == step_id), None)
    original = original_delivery_receipt(run, step, call.output) if step else None
    if (
        not step
        or not _binding_valid(run, step, call, run.metadata.get("runtime_context") or {}, frozen)
        or not original
        or not _PROVIDER_ID.fullmatch(str(original.get("provider_message_id", "")))
    ):
        _deny("原发送记录或平台消息编号不可核验", 409)
    if (
        not origin.get("approval_id")
        or not origin.get("task_id")
        or frozen.get("kellai_connection_sha256") != binding.connection_identity_sha256(ticket)
        or call.params.get("channel_type") != "chatwoot"
        or not _ADDRESS.fullmatch(str(call.params.get("contact_id", "")))
        or type(call.params.get("customer_id")) is not int
        or call.params["customer_id"] <= 0
    ):
        _deny("原审批未绑定当前连接或完整的渠道身份", 409)
    challenge = secrets.token_urlsafe(24)
    pending = {
        **identity,
        **{key: call.params[key] for key in ("customer_id", "channel_type", "contact_id")},
        "challenge_id": secrets.token_urlsafe(18),
        "digest": hashlib.sha256(challenge.encode()).hexdigest(),
        "expires_at": int(time()) + 600,
        "request_id": delivery_request_id(run_id, step_id),
        "task_id": origin["task_id"],
        "approval_id": origin["approval_id"],
        "outbound_id": str(original["provider_message_id"]),
    }
    with owner_contact_state(ticket, mutation="owner_challenge") as record:
        record["pending"] = pending
    return {
        "challenge_id": pending["challenge_id"],
        "reply_text": challenge,
        "request_id": pending["request_id"],
        "expires_at": pending["expires_at"],
    }


def _pending(record, identity, challenge_id):
    pending = record.get("pending") or {}
    if (
        pending.get("challenge_id") != challenge_id
        or pending.get("expires_at", 0) <= time()
        or any(pending.get(key) != value for key, value in identity.items())
    ):
        _deny("主人身份验证已失效", 409)
    return pending


def confirm_owner_contact(context, challenge_id, provider_id):
    ticket, identity = _owner_identity(context)
    with owner_contact_state(ticket) as record:
        pending = _pending(record, identity, challenge_id)
    reply = read_owner_reply(context, pending["request_id"], provider_id)
    if (
        any(
            reply.get(key) != pending[key]
            for key in ("contact_id", "channel_type", "task_id", "approval_id")
        )
        or not isinstance(reply.get("reply_to_provider_message_id"), str)
        or reply["reply_to_provider_message_id"] != pending["outbound_id"]
        or not hmac.compare_digest(
            hashlib.sha256(reply["content"].encode()).hexdigest(), pending["digest"]
        )
    ):
        _deny("入站回复与原验证或发件人不符", 409)
    ticket, current = _owner_identity(context)
    with owner_contact_state(ticket, mutation="owner_confirm") as record:
        if _pending(record, current, challenge_id) != pending:
            _deny("验证期间主人通讯绑定已变化", 409)
        active = {
            **identity,
            **{k: pending[k] for k in ("channel_type", "customer_id", "contact_id")},
            "provider_contact_id": reply["provider_contact_id"],
            "owner_binding_id": secrets.token_urlsafe(18),
        }
        record.update(active=active)
        record.pop("pending")
        return dict(active)


@contextmanager
def current_owner_contact(context, expected_owner=None):
    ticket, identity = _owner_identity(context)
    with owner_contact_state(ticket) as record:
        active = record.get("active")
        if (
            not isinstance(active, dict)
            or any(active.get(key) != value for key, value in identity.items())
            or (expected_owner is not None and active != expected_owner)
        ):
            _deny("当前主人通讯身份尚未绑定或已变化", 409)
        yield dict(active)


def owner_contact_for(context):
    with current_owner_contact(context) as contact:
        return contact


def revoke_owner_contact(context):
    ticket, _ = _owner_identity(context)
    with owner_contact_state(ticket, mutation="owner_revoke") as record:
        record.clear()
