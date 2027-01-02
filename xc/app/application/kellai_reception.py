"""Kellai reception. Only the paired wallet may resolve official connectors or secrets."""

from __future__ import annotations

import asyncio
import logging
import re
import time

from app.application import kellai_binding_app_service as binding
from app.application import user_cs_im_bridge as cs
from app.application.agent_orchestrator.run_models import AgentStep
from app.application.agent_orchestrator.tool_executor import AgentToolExecutor
from app.application.agent_orchestrator.tool_permission import actor_tool_denial
from app.domain.shared_services import kellai_binding_store as wallet
from app.infrastructure.kellai_client import KellaiRequestError, request_kellai
from app.utils.operational_errors import BOUNDARY_ERRORS
from app.utils.path_io.json_records import canonical_digest

logger = logging.getLogger(__name__)
_REQUIRED = {"receive", "listen", "reply"}
_EMPLOYEE = cs._CS_EMPLOYEE_ID
_ID = re.compile("[A-Za-z0-9_-]{1,80}")


def _check(condition):
    if not condition:
        raise KellaiRequestError("接待授权、账号或回读不匹配", 403)


def _id(value):
    _check(isinstance(value, str) and _ID.fullmatch(value))
    return value


def _peer(ticket, path, body=None):
    """Closed loopback contract. Never use an address or HTTP instructions from a tool."""
    result = request_kellai("reception/" + path, ticket, body)
    data = result.get("data")
    _check(result.get("success") is True and isinstance(data, dict))
    _check(
        all(
            data.get(key) == str(ticket[key])
            for key in ("connection_id", "xcmax_tenant_id", "xcmax_user_id")
        )
    )
    owner = str((ticket.get("authorized_by") or {}).get("id") or "")
    _check(owner and data.get("kellai_owner_id") == owner)
    return data


def _supports(values, required=_REQUIRED):
    return isinstance(values, list) and all(x in values for x in required)


def _options(ticket, source):
    doc = _peer(ticket, f"sources/{source}/official")
    if doc.get("source") != source or doc.get("official_verified") is not True:
        return
    methods = doc.get("methods")
    _check(isinstance(methods, list) and len(methods) <= 32)
    grant = _peer(ticket, f"sources/{source}/grant")
    _check(grant.get("source") == source)
    live = grant.get("capabilities")
    if not isinstance(live, dict):
        return
    for method in methods:
        if not (isinstance(method, dict) and method.get("transport") in ("webhook", "poll")
                and method.get("auth") == "delegated" and method.get("paid") is False
                and _supports(method.get("operations"))):
            continue
        name = _id(method.get("id"))
        if not _supports(live.get(name)):
            continue
        choice = {"source": source, "method": name, "account": _id(grant.get("account"))}
        if grant.get("state") == "consent_required" and grant.get("requestable") is True:
            yield "requests", choice
            continue
        expires = grant.get("expires_at")
        if (grant.get("state") == "active" and type(expires) is int and expires > time.time()
                and _supports(grant.get("scopes"), _REQUIRED | {"connect"})
                and grant.get("employee") == _EMPLOYEE and grant.get("audience") == "inbound_private"):
            yield "candidates", {
                **choice, "transport": method["transport"], "revision": _id(doc.get("revision")),
                "grant_id": _id(grant.get("grant_id")), "expires_at": expires, "employee": _EMPLOYEE,
            }


def discover(ticket):
    """Search hits never establish an entitlement. The wallet attests official methods."""
    rows = _peer(ticket, "sources").get("sources")
    _check(isinstance(rows, list) and len(rows) <= 16)
    result = {"candidates": [], "requests": []}
    for source in rows:
        for kind, target in _options(ticket, _id(source)):
            result[kind].append(target)
    return {**result, "reception": readback(ticket)}


def _ticket(context, connection_id):
    ticket = binding.scoped_connection(context=context, scope=wallet.RECEPTION)
    _check(ticket["connection_id"] == connection_id and ticket["xcmax_tenant_id"])
    _check(actor_tool_denial("kellai", "discover_reception", context, {}) is None)
    return ticket


def _enabled():
    from app.application.employee_runtime.loader import (
        resolve_pack_dir,
        verify_direct_python_pack_trust,
    )
    from app.mod_sdk.product_plane import employee_pack_allowed_in_runtime

    path = resolve_pack_dir(_EMPLOYEE)
    if (
        not path
        or not employee_pack_allowed_in_runtime(_EMPLOYEE)
        or not verify_direct_python_pack_trust(path)[0]
    ):
        return False
    cfg = cs.load_im_config()
    return cfg.get("enabled") is True and cfg.get("auto_reply_enabled") is True


def _custody(ticket, record, state):
    # The account grant is never returned. Require wallet readback of its vault
    # metadata, including the exact owner, provider account and lifetime.
    target = state["target"]
    _check(record.get("credential_store") == "os_keyring" and record.get("grant_active") is True)
    custody = record.get("custody")
    _check(isinstance(custody, dict) and custody.get("verified") is True and custody == {
        "tenant": str(ticket["xcmax_tenant_id"]), "owner": str(ticket["authorized_by"]["id"]),
        **{k: target[k] for k in ("source", "account", "grant_id", "expires_at")}, "verified": True,
    })
    _check(record.get("binding_id") == state["binding_id"] and record.get("target") == target)
    operations = record.get("operations")
    _check(_supports(operations) and len(operations) == len(_REQUIRED))


def _active(ticket, state):
    """A local row, queued activation, or documentation is never listener evidence."""
    target = state["target"]
    _check(target["expires_at"] > time.time() and _enabled())
    _check(("candidates", target) in _options(ticket, _id(target["source"])))
    record = _peer(ticket, "bindings/" + state["binding_id"])
    _custody(ticket, record, state)
    _check(record.get("listening") is True and record.get("connected") is True)
    _check(record.get("audience") == "inbound_private" and record.get("employee") == _EMPLOYEE)
    start = record.get("start_cursor")
    _check(type(start) is int and 0 <= start < 10**18)
    _check(state.get("start_cursor", start) == start)
    return start


def readback(ticket):
    state = wallet.reception_state(ticket)
    if not state or state.get("status") == "authorization_required":
        return {"listening": False, "status": state.get("status", "unconfigured")}
    if state["target"]["expires_at"] <= time.time():
        return {"listening": False, "status": "expired"}
    try:
        restored = wallet.reception_context()
        _check(restored and restored[0] == ticket["connection_id"])
        _active(_ticket(restored[1], restored[0]), state)
    except BOUNDARY_ERRORS:
        return {"listening": False, "status": "unverified"}
    return {
        "listening": state.get("cursor") is not None,
        **{k: state[k] for k in ("binding_id", "status", "cursor") if k in state},
        **{k: state["target"][k] for k in ("source", "account", "employee", "transport")},
    }


def _save(ticket, state, status, **changes):
    return wallet.reception_state(ticket, update=(state, {**state, **changes, "status": status}))


def _connect(ticket, state):
    key = state["binding_id"]
    info = _peer(ticket, "connections/" + key)
    target = state["target"]
    _custody(ticket, info, state)
    _check(info.get("connected") is True and info.get("verified_account") == target["account"])
    _check(target["expires_at"] > time.time() and _enabled())
    _check(("candidates", target) in _options(ticket, _id(target["source"])))
    state = _save(ticket, state, "subscribing")
    _peer(
        ticket,
        "bindings",
        {
            "binding_id": key,
            "target": target,
            "operations": sorted(_REQUIRED),
            "audience": "inbound_private",
            "start": "new_only",
        },
    )
    return state


def _enroll(ticket, previous):
    result = AgentToolExecutor().execute(
        AgentStep("discovery", "kellai", "discover_reception", idempotent=True),
        runtime_context=ticket.context,
    )
    _check(result.get("success") is True)
    options = result["data"]["candidates"]
    if not options:
        requests = result["data"]["requests"]
        if previous or len(requests) != 1:
            return previous
        requested = requests[0]
        key = canonical_digest([ticket["connection_id"], requested])
        state = _save(ticket, {}, "authorization_required", requested=requested)
        _peer(
            ticket,
            "authorization-requests",
            {
                **requested,
                "request_id": key,
                "scopes": sorted(_REQUIRED | {"connect"}),
                "employee": _EMPLOYEE,
                "audience": "inbound_private",
            },
        )
        return state
    if previous:
        options = [t for t in options if all(t.get(k) == v for k, v in previous["requested"].items())]
    if len(options) != 1:
        return previous
    target = options[0]
    key = canonical_digest([ticket["connection_id"], target])
    state = _save(ticket, previous, "connecting", target=target, binding_id=key)
    # Persist before POST. Lost response => GET this connection only, never replay a write.
    _peer(ticket, "connections", {"binding_id": key, "target": target, "require_store": "os_keyring"})
    return state


def reconcile():
    restored = wallet.reception_context()
    if not restored:
        return "disabled"
    if not _enabled():
        return "employee_unavailable"
    connection_id, context = restored
    ticket = _ticket(context, connection_id)
    state = wallet.reception_state(ticket)
    if not state or state.get("status") == "authorization_required":
        state = _enroll(ticket, state)
        if not state or state["status"] == "authorization_required":
            return state.get("status", "no_authorized_connector")
    if state["target"]["expires_at"] <= time.time():
        return "expired"
    if state["status"] == "connecting":
        state = _connect(ticket, state)
    start = _active(ticket, state)
    if "cursor" not in state:
        state = _save(ticket, state, "listening", cursor=start, start_cursor=start)
    return state["status"]


async def recover_reception():
    try:
        return await asyncio.to_thread(reconcile)
    except BOUNDARY_ERRORS:
        logger.warning("客来来自动接待未确认，保留原状态待回读")
        return "unverified"
