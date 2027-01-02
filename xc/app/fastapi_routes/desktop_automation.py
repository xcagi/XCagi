"""Application profiles and authenticated Agent workflows for the desktop host."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.application import desktop_consent
from app.application.agent_orchestrator.runtime_context import request_runtime_context
from app.application.computer_use import ComputerUseService
from app.desktop_automation.profiles import ProfileStoreUnavailable
from app.fastapi_routes._route_helpers import route_failure, route_success
from app.fastapi_routes.tools_execute import run_tools_execute_agent
from app.infrastructure.auth.dependencies import get_logged_in_user, require_admin_user

router = APIRouter(
    prefix="/api/desktop/automation",
    tags=["desktop-automation"],
    dependencies=[Depends(get_logged_in_user)],
)


class RunWorkflowBody(BaseModel):
    app_id: str = Field(..., min_length=1, max_length=64)
    workflow: Literal["open_app", "app_status"]
    params: dict[str, Any] = Field(default_factory=dict)
    driver: Literal["", "mac"] = ""


class DesktopConsent(BaseModel):
    action: Literal["prepare", "allow", "stop", "state"]
    signature: str = Field(default="", pattern=r"^[a-f0-9]{0,64}$")


@router.post("/control")
async def desktop_control(body: DesktopConsent, request: Request):
    if not request.client or request.client.host not in {"127.0.0.1", "::1"}:
        raise HTTPException(status_code=403, detail="只能在本机工作台使用电脑控制")
    from app.application.desktop_admin_gate import local_admin_request
    from app.fastapi_routes.workspace_prefs_routes import get_enterprise_intelligence

    actor = request_runtime_context(request).get("_actor_authorization") or {}
    level = 0
    if body.action != "stop":
        if local_admin_request.get():
            level = await desktop_consent.platform_level(request)
        else:
            snapshot = await get_enterprise_intelligence(request, Response())
            level = desktop_consent.effective_level(snapshot, platform=False)
    try:
        if level < 4 and body.action != "stop":
            if desktop_consent._session(actor):
                desktop_consent.consent(actor, "stop")
            if body.action != "state":
                raise PermissionError("本机控制需要 L4 或以上")
        challenge = (
            ""
            if body.action == "state"
            else desktop_consent.consent(actor, body.action, body.signature)
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return route_success(level=level, challenge=challenge, active=desktop_consent.allows(actor))


@router.post("/reception")
async def reception(body: dict[str, str], request: Request, background: BackgroundTasks):
    from app.application.desktop_consent import reception_level
    from app.application.douyin_reception import respond
    from app.utils.deployment import is_desktop_mode

    if not is_desktop_mode() or not request.client or request.client.host not in {"127.0.0.1", "::1"}:
        raise HTTPException(status_code=403, detail="仅限本机桌面端")
    if await reception_level(request) < 5:
        raise HTTPException(status_code=403, detail="自动接待需要 L5 或以上")
    try:
        return await respond(request, request_runtime_context(request), body, background)
    except (PermissionError, ValueError) as exc:
        return {"error": str(exc)}


@router.post("/douyin-tools")
async def douyin_tools_poll(body: dict[str, Any], request: Request):
    from app.application.desktop_admin_gate import local_admin_request
    from app.application.desktop_consent import reception_level
    from app.application.tools.douyin_tools import receive_poll
    from app.utils.deployment import is_desktop_mode

    if (
        not is_desktop_mode()
        or not request.client
        or request.client.host not in {"127.0.0.1", "::1"}
        or not local_admin_request.get()
    ):
        raise HTTPException(status_code=403, detail="仅限本机桌面主进程调用")
    if await reception_level(request) < 5:
        raise HTTPException(status_code=403, detail="自动接待需要 L5 或以上")
    try:
        return await receive_poll(request_runtime_context(request), body, request=request)
    except (PermissionError, ValueError) as exc:
        return {"error": str(exc)}


@router.post("/wechat-reception")
async def wechat_reception(body: dict[str, Any], request: Request):
    from app.application.desktop_consent import reception_level
    from app.application.wechat_reception import generate_reply
    from app.utils.deployment import is_desktop_mode

    if not is_desktop_mode() or not request.client or request.client.host not in {"127.0.0.1", "::1"}:
        raise HTTPException(status_code=403, detail="仅限本机桌面端")
    if await reception_level(request) < 5:
        raise HTTPException(status_code=403, detail="自动回复需要 L5 或以上")
    result = await generate_reply(request, request_runtime_context(request), body)
    # Both desktop receivers send any nonempty reply, regardless of action.
    if result.get("support_help_state") == "customer_scope_required":
        result.pop("reply", None)
        result.update(action="skip", reason="客户身份待核，仅保留内部求助")
    return result


def _check_campus_desktop(request: Request) -> None:
    from app.utils.deployment import is_desktop_mode

    if not is_desktop_mode() or not request.client or request.client.host not in {"127.0.0.1", "::1"}:
        raise HTTPException(status_code=403, detail="仅限本机桌面端")


@router.post("/wechat-local-inbox")
async def wechat_local_inbox(body: dict[str, Any], request: Request):
    import asyncio

    from app.application.desktop_consent import reception_level
    from app.application.wechat_local_db import read_recent_incoming

    _check_campus_desktop(request)
    if await reception_level(request) < 5:
        raise HTTPException(status_code=403, detail="自动回复需要 L5 或以上")
    contacts = [str(x).strip() for x in (body.get("contacts") or []) if str(x).strip()][:50]
    return await asyncio.to_thread(read_recent_incoming, contacts)


@router.post("/wechat-chats")
async def wechat_chats(request: Request, body: dict[str, Any] | None = None):
    import asyncio

    from app.application.desktop_consent import reception_level
    from app.application.wechat_local_db import list_chats

    _check_campus_desktop(request)
    if await reception_level(request) < 5:
        raise HTTPException(status_code=403, detail="需要 L5 或以上")
    payload = body if isinstance(body, dict) else {}
    return await asyncio.to_thread(
        list_chats,
        int(payload.get("limit") or 100),
        bool(payload.get("include_hidden", True)),
        str(payload.get("q") or ""),
    )


@router.post("/wechat-groups")
async def wechat_groups(request: Request, body: dict[str, Any] | None = None):
    import asyncio

    from app.application.desktop_consent import reception_level
    from app.application.wechat_local_db import list_groups

    _check_campus_desktop(request)
    if await reception_level(request) < 5:
        raise HTTPException(status_code=403, detail="需要 L5 或以上")
    payload = body if isinstance(body, dict) else {}
    return await asyncio.to_thread(
        list_groups,
        int(payload.get("limit") or 100),
        str(payload.get("q") or ""),
    )


async def _outbox_host(request: Request, context: dict[str, Any]) -> str:
    """A particular desktop activation, login and tenant own the claim and all evidence."""
    import hmac
    import json
    import re

    generation = getattr(request, "headers", {}).get("x-xcagi-outbox-generation", "")
    actor = context.get("_actor_authorization") or {}
    session = desktop_consent._session(actor)
    shell = getattr(request, "headers", {}).get("x-xcmax-client-shell")
    if (not re.fullmatch("[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}", generation)
            or not session or shell not in ("admin", "enterprise")
            or actor["user_id"] != context.get("user_id") or actor["tenant_id"] != context.get("tenant_id")
            or actor.get("mod_id", "") != context.get("mod_id", "")):
        return ""
    key = desktop_consent._host_key()
    if not key:
        return ""
    prefix = f"xcagi-outbox-v2:{request.method}:{request.url.path}:{generation}:"
    requested = request.headers.get("x-xcagi-outbox-item", "")
    if requested:
        if request.method != "GET" or not re.fullmatch("wxactive-[0-9a-f]{16}", requested):
            return ""
        prefix += requested + ":"
    proof = hmac.digest(key, prefix.encode() + await request.body(), "sha256").hex()
    if not hmac.compare_digest(proof, request.headers.get("x-xcagi-outbox-proof", "")):
        return ""
    scope = [generation, session, actor["session_row_id"], actor["user_id"], actor["tenant_id"], context.get("mod_id"), shell]
    return hmac.digest(key, json.dumps(scope).encode(), "sha256").hex()


@router.get("/wechat-outbox")
async def wechat_outbox_claim(request: Request):
    from app.application.desktop_consent import reception_level
    from app.application.wechat_reception import campus_outbox_claim

    _check_campus_desktop(request)
    if await reception_level(request) < 5:
        raise HTTPException(status_code=403, detail="自动回复需要 L5 或以上")
    from app.application.support_employee_origin import recover_support_reviews
    context = request_runtime_context(request)
    try:
        await recover_support_reviews(request, context)
    except Exception:  # noqa: BLE001 - keep original outbox available; never replay a message
        import logging
        logging.getLogger(__name__).warning("客服接管待核对原任务")
    context["_outbox_host"] = await _outbox_host(request, context)
    context["_outbox_item"] = getattr(request, "headers", {}).get("x-xcagi-outbox-item", "")
    return await campus_outbox_claim(context)


@router.post("/wechat-outbox/ack")
async def wechat_outbox_ack(body: dict[str, Any], request: Request):
    from app.application.desktop_consent import reception_level
    from app.application.wechat_reception import campus_outbox_ack

    _check_campus_desktop(request)
    if await reception_level(request) < 5:
        raise HTTPException(status_code=403, detail="自动回复需要 L5 或以上")
    context = request_runtime_context(request)
    context["_outbox_host"] = await _outbox_host(request, context)
    if not context["_outbox_host"]:
        raise HTTPException(status_code=403, detail="无法核实外发原会话")
    return await campus_outbox_ack(context, body)


@router.post("/campus-sales")
async def campus_sales_control(body: dict[str, Any], request: Request):
    from app.application.desktop_consent import reception_level
    from app.application.wechat_reception import campus_control

    _check_campus_desktop(request)
    if await reception_level(request) < 5:
        raise HTTPException(status_code=403, detail="需要 L5 或以上")
    return await campus_control(request, request_runtime_context(request), body)


class LiveQuestion(BaseModel):
    question: str = Field(min_length=1, max_length=120)
    history: list[tuple[str, str]] = Field(default_factory=list, max_length=2)


@router.post("/live-answer")
async def answer_on_stage(body: LiveQuestion, request: Request):
    from app.application.live_answer import live_answer

    if not request.client or request.client.host not in {"127.0.0.1", "::1"}:
        raise HTTPException(status_code=403, detail="仅限本机直播工作台")
    if any(len(q) > 120 or len(a) > 80 for q, a in body.history):
        raise HTTPException(status_code=422, detail="对话超长")
    return await live_answer(request, request_runtime_context(request), body.question, body.history)


class RegisterProfileBody(BaseModel):
    profile: dict[str, Any]


_PROFILE_RESPONSES = {503: {"description": "Application profile store unavailable"}}


def _profiles_unavailable():
    return route_failure(503, error_code="desktop_profiles_unavailable", message="无法读取或保存桌面应用档案")


@router.get("/status", responses=_PROFILE_RESPONSES)
def automation_status():
    service = ComputerUseService()
    try:
        count = len(service.list_profiles())
    except ProfileStoreUnavailable:
        return _profiles_unavailable()
    return route_success(data={
        "scope": "application_profiles",
        "profiles": count,
        "drivers": {
            "windows": False,
            "mac": service.profile_driver_available(),
            "mcp_wechat": False,
        },
    })


@router.get("/profiles", responses=_PROFILE_RESPONSES)
def list_profiles():
    try:
        profiles = ComputerUseService().list_profiles()
    except ProfileStoreUnavailable:
        return _profiles_unavailable()
    return route_success(data={"profiles": profiles})


@router.get("/profiles/{app_id}", responses=_PROFILE_RESPONSES)
def get_profile(app_id: str):
    try:
        profile = ComputerUseService().get_profile(app_id)
    except ProfileStoreUnavailable:
        return _profiles_unavailable()
    if not profile:
        raise HTTPException(status_code=404, detail="profile not found")
    return route_success(data=profile)


@router.post("/profiles", dependencies=[Depends(require_admin_user)], responses=_PROFILE_RESPONSES)
def register_profile(body: RegisterProfileBody):
    result = ComputerUseService().register_profile(body.profile)
    if result.get("error_code") == "desktop_profiles_unavailable":
        return _profiles_unavailable()
    return {"success": result.get("success", False), "data": result}


@router.post("/workflow/run", responses={202: {"description": "Awaiting approval or completion"}})
def run_workflow(body: RunWorkflowBody, request: Request, response: Response):
    """Open a registered app or read its status. For open_app, send an Idempotency-Key header."""
    receipt, status = run_tools_execute_agent(
        request=request,
        body={
            "tool_id": "desktop_automation",
            "action": body.workflow,
            "params": {"app_id": body.app_id},
        },
        route_path="/api/desktop/automation/workflow/run",
    )
    response.status_code = status
    data = receipt.get("result", {"success": False, "error": receipt.get("message")})
    return {**receipt, "data": data}
