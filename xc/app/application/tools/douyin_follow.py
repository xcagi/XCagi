"""One authenticated local foreground tool. The bound browser owns all platform interaction."""

import asyncio
import hashlib
import hmac
import json
import re
import secrets
import time
from contextlib import closing

from app.application.desktop_admin_gate import local_admin_request
from app.application.desktop_consent import _host_key, _session, platform_level
from app.domain.douyin_follow import NAME, explicit_follow, target_from_message
from app.infrastructure.auth.agent_mod_scope import primary_admin

MISSING_TARGET = "没识别到要关注的抖音账号，请给主页链接、抖音号或昵称。"
PROMPT = (
    '本机提供工具 {"action":"douyin_follow","kind":"profile|number|name|fan","target":"当前指令原文里的目标","check":false}。'
    "用户明确要求关注或查询某个抖音账号时优先使用：主页链接用 profile，抖音号用 number，昵称用 name，查粉丝用 fan；"
    "只查询不关注时 check=true。只处理当前指令明确给出的单个账号，未给账号先问清，不要从历史或网页猜测目标。"
)
_RESULTS = {
    "fan_available": "在接待号的粉丝通知中找到同名账号，显示「回关」，尚未关注。",
    "fan_already": "在接待号的粉丝通知中找到同名账号，显示已关注。",
    "fan_candidate": "在粉丝通知中找到同名账号，无法确认关注状态，未操作。",
    "fan_missing": "当前可见的粉丝通知里没找到唯一匹配，请提供抖音号或主页链接。未操作。",
    "already": "已经关注，未重复点击。",
    "followed": "已关注，重新打开主页确认成功。",
    "pending": "已申请关注，等待对方通过。",
    "available": "尚未关注，未操作。",
    "verify": "抖音要求本人验证，请在抖音窗口处理。未确认关注成功。",
    "ambiguous": "不能唯一定位账号，请提供完整的抖音个人主页链接。未关注。",
    "unavailable": "未找到可确认的关注按钮，未点击。",
    "changed": "登录账号、接待状态或目标已变化，未点击。",
    "manual": "审批模式已改变，未关注。",
    "unknown": "关注结果未确认，请先在抖音核对，未自动重试。",
}

# A single in-process, login-scoped rendezvous. No buffered writes survive a logout.
_waiters = {}
_calls = {}


def _identity(context, binding):
    session = _session(context.get("_actor_authorization") or {})
    if not (local_admin_request.get() and primary_admin(context) and session and _host_key()):
        raise PermissionError("抖音关注仅限本机主管理员")
    return binding, hashlib.sha256(session.encode()).digest()


def _sign(payload, *, result=False):
    tag = "xcagi-follow-result-v1:" if result else "xcagi-follow-v1:"
    return hmac.digest(_host_key(), (tag + payload).encode(), "sha256").hex()


async def receive(context, binding, data):
    key = _identity(context, binding)
    if data["action"] == "follow_result":
        raw = data.get("result", "")
        if not hmac.compare_digest(_sign(raw, result=True).encode(), data.get("signature", "").encode()):
            raise PermissionError("关注回执签名无效")
        result = json.loads(raw)
        pair = _calls.get(key)
        if pair and pair[0] == result.get("id") and not pair[1].done():
            pair[1].set_result(result)
        return {"action": "recorded"}
    if key in _waiters:
        return {"action": "busy"}
    waiter = _waiters[key] = asyncio.get_running_loop().create_future()
    try:
        return await asyncio.wait_for(waiter, 20)
    except TimeoutError:
        return {"action": "idle"}
    finally:
        if _waiters.get(key) is waiter:
            _waiters.pop(key)


async def _dispatch(key, waiter, kind, target, check):
    task = secrets.token_hex(16)
    payload = json.dumps({
        "tool": NAME, "id": task, "scope": key[0], "kind": kind, "target": target,
        "check": check, "issued": int(time.time() * 1000),
    }, ensure_ascii=False, separators=(",", ":"))
    future = asyncio.get_running_loop().create_future()
    _calls[key] = task, future
    try:
        waiter.set_result({"action": NAME, "payload": payload, "signature": _sign(payload)})
        return await asyncio.wait_for(future, 45)
    finally:
        _calls.pop(key, None)


async def resolve_contacts(context, binding, names):
    """Signed, one-shot name lookup. A read cannot click a follow or send button."""
    key = _identity(context, binding)
    waiter = _waiters.get(key)
    if key in _calls or not waiter or waiter.done():
        return None
    try:
        result = await _dispatch(key, waiter, "contacts", json.dumps(names, ensure_ascii=False), True)
        if result.get("state") != "contacts":
            return None
        matches = json.loads(result["slug"])
    except (TimeoutError, KeyError, TypeError, ValueError):
        return None
    if isinstance(matches, list) and len(matches) == len(names) and all(
        isinstance(m, str) and (not m or re.fullmatch(r"[\w-]{16,128}", m, re.ASCII)) for m in matches
    ):
        return matches


def approval_scope(context):
    from app.application.douyin_reception import account

    try:
        _, binding = account(context)
    except PermissionError:
        return None
    return [binding, _session(context.get("_actor_authorization") or {}), context.get("turn_id"),
            context.get("_local_admin_request"), context.get("chat_approval_mode")]


def invoke_approved(binding, context, params, *, readback=False):
    from app.application.tools.douyin_tools import _relay_invoke
    from app.application.tools.surface_authority import require_surface_authority

    if not readback:
        if params.get("check") is False and params.get("confirm") is not True:
            return {"success": False, "message": "实际关注需 check=false 且 confirm=true。"}
        require_surface_authority("douyin", "follow", params, context, approval_required=True)
    if not _host_key() or not primary_admin(context) or context.get("_local_admin_request") is not True:
        raise PermissionError
    # Only the main process owns the login-scoped listener. Never redispatch after a lost response.
    raw = json.dumps([binding, context["run_id"], context["step_id"], readback])
    packet = {"request": raw, "signature": _sign("agent:" + raw)}
    return _relay_invoke(binding, "follow", packet, 55.0, context) or _outcome("unknown", _RESULTS["unknown"])


def successful(state):
    return state in {"already", "followed", "available", "pending", "candidate", "fan_available", "fan_already", "fan_candidate"}


def _outcome(state, reply, check=False):
    ok = successful(state) and state != "followed" if check else state in {"already", "followed"}
    return {"success": ok, "state": state, "message": reply, "retryable": False,
            **({"execution_state": "unknown", "outcome_unknown": True} if state == "unknown" else {})}


async def receive_approved(request, context, binding, packet):
    from app.application.agent_orchestrator.approval_grant import approval_scope_matches
    from app.application.agent_orchestrator.run_repository import get_agent_run_repository
    from app.domain.task_lifecycle import execution_mode

    raw = str(packet.get("request") or "")
    if not request or not primary_admin(context) or not hmac.compare_digest(
        _sign("agent:" + raw).encode(), str(packet.get("signature") or "").encode()
    ):
        raise PermissionError("关注任务签名无效")
    scope, run_id, step_id, readback = json.loads(raw)
    run = await asyncio.to_thread(get_agent_run_repository().get, run_id)
    stored = run.metadata.get("runtime_context") if run else {}
    step = next((item for item in run.steps if item.step_id == step_id), None) if run else None
    if (scope != binding or not stored or not primary_admin(stored) or stored.get("employee_id")
            or stored.get("_local_admin_request") is not True or stored.get("source") != "xiaox_runtime"
            or stored.get("_actor_authorization") != context.get("_actor_authorization")
            or not stored.get("turn_id") or not step or (step.tool_id, step.action) != ("douyin", "follow")
            or not readback and (run.status != "running" or step.status != "running")
            or not approval_scope_matches(run, step)):
        raise PermissionError("原关注任务、身份或授权已变化")
    command = dict(step.params, action=NAME)
    check = readback or command.get("check") is not False or command["kind"] in ("name", "fan")
    if not check and (command.get("confirm") is not True or execution_mode.requests_read_only_turn(run.message)
                      or execution_mode.normalize_mode(stored.get(execution_mode.CONTEXT_KEY)) != "execute"):
        raise PermissionError("当前任务不允许关注")
    if readback:
        # The previous callback may have arrived just before the next long poll.
        key = _identity(context, binding)
        for _ in range(30):
            if key in _waiters:
                break
            await asyncio.sleep(0.05)
        stored = dict(stored, turn_id="readback:" + secrets.token_hex(16))
    state, reply = await execute(request, stored, run.message, dict(command, check=check), expected=binding)
    return _outcome(state, reply, check)


async def execute(request, context, message, command, *, expected=None):
    from app.application.douyin_reception import account, connect

    if not local_admin_request.get() or not primary_admin(context):
        return "disabled", "仅本机主管理员可以调用关注工具。未操作。"
    match = target_from_message(command, message)
    if not match:
        return "missing", MISSING_TARGET
    kind, target = match
    check = bool(command.get("check")) or kind in ("name", "fan")
    if not check and not explicit_follow(message, command):
        return "disabled", "未确认单一关注指令，请明确要求关注并附上抖音号或主页。未操作。"
    if not check and context.get("chat_approval_mode") != "full":
        return "manual", "未关注。请在本机小X选择全权限自动后再下达关注指令。"
    if await platform_level(request) < 5:
        return "disabled", "请先开启 L5 抖音接待。未关注。"
    _, binding = await asyncio.to_thread(account, context)
    if expected is not None and expected != binding:
        raise PermissionError("接待账号已变化")
    key = _identity(context, binding)
    waiter = _waiters.get(key)
    turn = context.get("turn_id")
    if not turn or key in _calls or not waiter or waiter.done():
        return "offline", "抖音接待未连接或正在处理其他关注请求。未操作。"
    with closing(connect()) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS follows (
            scope TEXT, turn TEXT, target TEXT, state TEXT, reply TEXT, PRIMARY KEY(scope,turn))""")
        db.execute("BEGIN IMMEDIATE")
        identity = ("?" if check else "") + kind + ":" + target
        previous = db.execute("SELECT target,state,reply FROM follows WHERE scope=? AND turn=?", (binding, turn)).fetchone()
        if previous:
            return previous[1:] if previous[0] == identity and previous[1] != "reviewed" else ("unknown", _RESULTS["unknown"])
        if not check and db.execute(
            "SELECT 1 FROM follows WHERE scope=? AND target IN (?,?) AND state='unknown'", (binding, identity, target)
        ).fetchone():
            return "unknown", _RESULTS["unknown"]
        db.execute("INSERT INTO follows VALUES (?,?,?,'unknown',?)",
                   (binding, turn, identity, _RESULTS["unknown"]))
    try:
        result = await _dispatch(key, waiter, kind, target, check)
    except TimeoutError:
        return "unknown", _RESULTS["unknown"]
    state, number = result.get("state"), result.get("number", "")
    if not isinstance(number, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{3,64}", number):
        number = ""
    if (not check and state == "verify") or (state == "followed" and (check or not number)):
        state = "unknown"
    if kind == "fan" and state in {"fan_available", "fan_already", "fan_candidate"}:
        slug = result.get("slug", "")
        if re.fullmatch(r"[a-zA-Z0-9_-]{16,128}", slug):
            reply = _RESULTS[state] + "主页 https://www.douyin.com/user/" + slug
        else:
            state, reply = "fan_missing", _RESULTS["fan_missing"]
    elif state == "candidate" and number and kind == "name":
        reply = f"找到同名候选，未关注。核对后可发「查关注抖音号 {number}」或「关注抖音号 {number}」。"
    else:
        state = state if state in _RESULTS else "unknown"
        reply = (f"抖音号 {number}，" if number else "") + _RESULTS[state]
    with closing(connect()) as db, db:
        if check and state in {"already", "pending", "available"}:
            db.execute("UPDATE follows SET state='reviewed' WHERE scope=? AND target IN (?,?) AND state='unknown'",
                       (binding, identity[1:], target))
        db.execute("UPDATE follows SET state=?,reply=? WHERE scope=? AND turn=?", (state, reply, binding, turn))
    return state, reply
