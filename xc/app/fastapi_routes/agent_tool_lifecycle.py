"""HTTP API for tenant-scoped AI tool registration and employee discovery."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Body, Request
from fastapi.responses import JSONResponse

from app.application import agent_tool_lifecycle as service
from app.application.agent_tool_lifecycle import Actor, ToolLifecycleError
from app.fastapi_routes.agent_tool_reviews import register_reviews
from app.infrastructure.auth.tenant_context import is_platform_admin, tenant_id_for_user
from app.infrastructure.tenant_scope import current_tenant_id
from app.utils.operational_errors import BOUNDARY_ERRORS

router = APIRouter(prefix="/api/agent-tools", tags=["agent-tools"])


def _fail(exc: ToolLifecycleError) -> JSONResponse:
    error: dict[str, Any] = {"code": exc.code, "message": exc.message}
    error.update(exc.extra)
    return JSONResponse({"ok": False, "error": error}, status_code=exc.status)


def _ok(data: Any, status: int = 200) -> JSONResponse:
    return JSONResponse({"ok": True, "data": data}, status_code=status)


def _tenant() -> int:
    tenant = current_tenant_id()
    if tenant is None:
        raise ToolLifecycleError("tenant_required", "缺少已登录的企业范围", 401)
    return int(tenant)


def _role_from_user(user: Any) -> str:
    for attr in ("role", "account_role", "tier"):
        value = str(getattr(user, attr, "") or "").strip().lower()
        if value in {"admin", "employee", "readonly"}:
            return value
    return "employee"


def actor_from_request(request: Request) -> Actor:
    """Resolve the actor from the server session. Client tenant_id is ignored."""
    tenant = _tenant()
    user = None
    try:
        from app.infrastructure.auth.dependencies import resolve_session_user

        user = resolve_session_user(request)
    except BOUNDARY_ERRORS:
        user = None
    if user is not None and not getattr(user, "is_active", True):
        raise ToolLifecycleError("account_disabled", "账户已被禁用", 403)
    if user is not None and getattr(user, "id", None) is not None:
        if tenant_id_for_user(user) != tenant and not is_platform_admin(user):
            raise ToolLifecycleError("tenant_forbidden", "当前账号不属于此企业", 403)
        role = _role_from_user(user)
        employee_id = str(getattr(user, "employee_id", "") or user.id)
        return Actor(str(user.id), role, None if role == "admin" else employee_id, tenant)
    raise ToolLifecycleError("auth_required", "请先登录后再管理工具", 401)


def _run(action: Callable[[], JSONResponse]) -> JSONResponse:
    try:
        return action()
    except ToolLifecycleError as exc:
        return _fail(exc)


@router.post("/employees")
def register_employee(request: Request, body: dict = Body(default_factory=dict)) -> JSONResponse:
    return _run(lambda: _ok(service.register_principal(actor_from_request(request), body), 201))


register_reviews(router, actor_from_request, _run, _ok)


@router.get("/discovery")
def employee_discovery(request: Request) -> JSONResponse:
    return _run(lambda: _ok(service.discovery(actor_from_request(request))))


@router.get("/audit")
def audit_log(request: Request, tool_id: str | None = None) -> JSONResponse:
    return _run(
        lambda: _ok(
            service.list_audit(actor_from_request(request), tool_id, dict(request.query_params))
        )
    )


@router.post("/permissions")
def grant_or_deny(request: Request, body: dict = Body(default_factory=dict)) -> JSONResponse:
    return _run(lambda: _ok(service.set_permission(actor_from_request(request), body), 201))


@router.post("/permissions/{permission_id}/revoke")
def revoke_permission(request: Request, permission_id: str) -> JSONResponse:
    return _run(lambda: _ok(service.revoke_permission(actor_from_request(request), permission_id)))


@router.post("/calls/{call_id}/finish")
def finish_call(request: Request, call_id: str) -> JSONResponse:
    return _run(lambda: _ok(service.finish_call(actor_from_request(request), call_id)))


@router.post("")
def create_tool(request: Request, body: dict = Body(default_factory=dict)) -> JSONResponse:
    return _run(lambda: _ok(service.create_tool(actor_from_request(request), body), 201))


@router.get("")
def list_tools(request: Request) -> JSONResponse:
    return _run(
        lambda: _ok(service.list_tools(actor_from_request(request), dict(request.query_params)))
    )


@router.get("/{tool_id}")
def get_tool(request: Request, tool_id: str) -> JSONResponse:
    return _run(
        lambda: _ok(
            service.get_tool(actor_from_request(request), tool_id, dict(request.query_params))
        )
    )


@router.put("/{tool_id}")
def update_tool(
    request: Request, tool_id: str, body: dict = Body(default_factory=dict)
) -> JSONResponse:
    return _run(lambda: _ok(service.update_tool(actor_from_request(request), tool_id, body)))


@router.post("/{tool_id}/validate")
def validate_tool(
    request: Request, tool_id: str, body: dict = Body(default_factory=dict)
) -> JSONResponse:
    return _run(
        lambda: _ok(service.validate_tool_schema(actor_from_request(request), tool_id, body))
    )


@router.post("/{tool_id}/publish")
def publish_tool(
    request: Request, tool_id: str, body: dict = Body(default_factory=dict)
) -> JSONResponse:
    return _run(lambda: _ok(service.publish_tool(actor_from_request(request), tool_id, body)))


@router.post("/{tool_id}/reviewed-public-guide/approve")
def approve_reviewed_public_guide(request: Request, tool_id: str, body: dict = Body(default_factory=dict)) -> JSONResponse:
    """Explicit existing tool-registry admin confirmation, not publish/grant by itself."""
    def action() -> JSONResponse:
        import json
        import uuid

        from app.application.agent_orchestrator.result_verification import _accepted_report_valid
        from app.application.agent_orchestrator.run_repository import get_agent_run_repository
        from app.application.agent_orchestrator.run_sql_repository import (
            SQLAlchemyAgentRunRepository,
        )
        from app.application.agent_orchestrator.runtime_context import request_runtime_context
        from app.application.employee_runtime.reviewed_public_guide import (
            approve_public_guide_for_original_employee,
        )
        from app.application.support_public_guide import valid_public_guide
        from app.application.tools.registered_capabilities import execute_registered_capability

        actor = actor_from_request(request)
        fields = {"version_id", "parent_run_id", "source_run_id", "source_call_id"}
        if actor.role != "admin" or set(body) != fields or any(not isinstance(body.get(k), str) or not body[k] or len(body[k]) > 160 for k in fields):
            raise ToolLifecycleError("reviewed_guide_approval_required", "仅管理员可确认原已核实助手工具版本", 403)
        context = request_runtime_context(request)
        if context.get("_local_admin_request") is not True or not context.get("_actor_authorization"):
            raise ToolLifecycleError("reviewed_guide_host_required", "需要已认证本机管理端确认", 403)

        def readback(params: dict) -> dict:
            # Fixed existing registered capability only; original source params
            # are reread from SQL by the reviewed binding helper, not request JSON.
            recheck = {**context, "turn_id": "reviewed-guide-recheck-" + uuid.uuid4().hex}
            raw = execute_registered_capability({"tool_id": "support_public", "action": "guide", "params": params}, runtime_context=recheck)
            result = json.loads(raw)
            if result.get("success") is not True or result.get("execution_state") != "completed":
                return {}
            repository = get_agent_run_repository()
            if not isinstance(repository, SQLAlchemyAgentRunRepository):
                return {}
            run = repository.get(str(result.get("run_id") or ""))
            if run is None or run.status != "completed" or str(run.user_id) != str(actor.actor_id):
                return {}
            candidates = [call for call in run.tool_calls if call.tool_id == "support_public" and call.action == "guide" and call.status == "completed" and call.params == params]
            if len(candidates) != 1:
                return {}
            call = candidates[0]
            step = next((step for step in run.steps if step.step_id == call.step_id), None)
            if step is None or not _accepted_report_valid(run, step, call) or not valid_public_guide(params, call.output.get("data") or {}):
                return {}
            return call.output

        binding = approve_public_guide_for_original_employee(context, actor=actor, tool_id=tool_id,
            version_id=body["version_id"], parent_run_id=body["parent_run_id"], source_run_id=body["source_run_id"],
            source_call_id=body["source_call_id"], requery_public_guide=readback)
        if binding is None:
            raise ToolLifecycleError("reviewed_guide_evidence_unverified", "原员工、同事件真实公开资料回执或该授权版本未核实", 409)
        return _ok(binding)

    return _run(action)


@router.post("/{tool_id}/unpublish")
def unpublish_tool(request: Request, tool_id: str) -> JSONResponse:
    return _run(lambda: _ok(service.unpublish_tool(actor_from_request(request), tool_id)))


@router.post("/{tool_id}/offline")
def offline_tool(request: Request, tool_id: str) -> JSONResponse:
    return _run(lambda: _ok(service.offline_tool(actor_from_request(request), tool_id)))


@router.post("/{tool_id}/relist")
def relist_tool(request: Request, tool_id: str) -> JSONResponse:
    return _run(lambda: _ok(service.relist_tool(actor_from_request(request), tool_id)))


@router.post("/{tool_id}/rollback")
def rollback_tool(
    request: Request, tool_id: str, body: dict = Body(default_factory=dict)
) -> JSONResponse:
    return _run(lambda: _ok(service.rollback_tool(actor_from_request(request), tool_id, body)))


@router.post("/{tool_id}/deprecate")
def deprecate_tool(
    request: Request, tool_id: str, body: dict = Body(default_factory=dict)
) -> JSONResponse:
    return _run(lambda: _ok(service.deprecate_version(actor_from_request(request), tool_id, body)))


@router.post("/{tool_id}/invoke")
def invoke_tool(
    request: Request, tool_id: str, body: dict = Body(default_factory=dict)
) -> JSONResponse:
    return _run(lambda: _ok(service.invoke_tool(actor_from_request(request), tool_id, body)))


@router.post("/{tool_id}/calls")
def begin_call(
    request: Request, tool_id: str, body: dict = Body(default_factory=dict)
) -> JSONResponse:
    return _run(lambda: _ok(service.begin_call(actor_from_request(request), tool_id, body), 201))
