"""Installed employee pack discovery and authenticated, synchronous task delivery."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

if TYPE_CHECKING:
    from app.domain.task_lifecycle.employee_work import EmployeeWork

logger = logging.getLogger(__name__)


def _execute_pack(work, *, pack_entry: str):
    from app.application.employee_runtime.executor import execute_employee_task_local
    from app.application.tools.workflow_spreadsheet_scope import employee_output_receipts

    result = execute_employee_task_local(
        work.employee_id,
        work.task,
        work.payload,
        user_id=work.user_id,
        workspace_root=work.workspace_root,
        runtime_context=work.runtime_context,
        pack_entry=pack_entry,
    )
    if result.get("success") is True:
        artifacts = employee_output_receipts(
            work.employee_id, result, work.runtime_context, work.workspace_root
        )
        if artifacts:
            result["artifacts"] = artifacts
    return result


def _pack_response(receipt: dict[str, Any], *, member_result: bool = False) -> JSONResponse:
    business = receipt.get("result")
    business = business if isinstance(business, dict) else {}
    outputs = business.get("outputs") if isinstance(business, dict) else None
    native = None
    if isinstance(outputs, list) and len(outputs) == 1 and isinstance(outputs[0], dict):
        native = outputs[0].get("output")
    ok = receipt.get("success") is True
    message = str(receipt.get("message") or receipt.get("error") or "")
    if not isinstance(native, dict) or "ok" not in native:
        native = {
            "ok": ok,
            "summary": message or str(business.get("summary") or ""),
            "items": [native] if ok and isinstance(native, dict) else [],
            "warnings": [],
            "error": "" if ok else message,
            "meta": {},
        }
    elif not ok and native.get("ok"):
        native = {**native, "ok": False, "error": message or "员工任务尚未核验"}
    fields = (
        "run_id",
        "agent_run_id",
        "task_id",
        "idempotency_key",
        "execution_state",
        "execution_status",
        "approval_request_id",
        "deduplicated",
        "requires_reconciliation",
        "retryable",
        "error_code",
        "artifacts",
    )
    body = {key: receipt[key] for key in fields if key in receipt}
    delivered = ok or (
        member_result
        and receipt.get("execution_state") == "failed"
        and business.get("member_returned") is True
        and native.get("ok") is False
    )
    body.update(success=delivered, data=native)
    if not delivered:
        body["error"] = native.get("error") or message
    code = 200
    if receipt.get("error_code") in {
        "tool_identity_required",
        "tool_permission_denied",
        "employee_file_access_denied",
        "employee_host_admin_required",
    }:
        code = 403
    elif receipt.get("execution_state") in {
        "unknown",
        "running",
        "queued",
        "waiting_input",
        "waiting_auth",
        "waiting_user",
        "waiting_approval",
    }:
        code = 202
    return JSONResponse(body, status_code=code)


def run_employee_pack_request(
    request: Request,
    employee_id: str,
    stem: str,
    payload: dict[str, Any],
    *,
    member: tuple[str, Callable[[EmployeeWork], dict[str, Any]]] | None = None,
):
    from app.application.agent_orchestrator.runtime_context import without_runtime_identity
    from app.fastapi_routes.domains.agent.route_support import request_runtime_context

    context = request_runtime_context(request)
    from app.application.admin_control.employee_run import execute_admitted_employee
    from app.application.agent_orchestrator.business_action_ledger import canonical_hash
    from app.application.agent_orchestrator.unified_task import UnifiedTaskConflictError
    from app.application.office_parse_app_service import EMPLOYEE_BY_SUFFIX
    from app.domain.task_lifecycle.employee_work import EmployeeWork
    from app.domain.workbook_write_contract import WORKBOOK_WRITER
    from app.fastapi_routes.admin_control.employee_execution import _request_key
    from app.infrastructure.auth.agent_mod_scope import _bound_actor
    from app.infrastructure.tenant_scope import owned_tenant_scope, tenant_scope
    from app.mod_sdk.owner_workspace import owner_workspace

    tenant = str(context.get("tenant_id") or "")
    context["tenant_id"] = tenant
    host_workspace = Path(context["workspace_root"])
    actor = _bound_actor(context)
    platform = actor.role == "admin" and actor.tier == "admin" and actor.tenant_id is None
    workspace = (
        host_workspace
        if platform
        else owner_workspace(employee_id, owner_id=f"{tenant}/{actor.id}").root
    )
    context["workspace_root"] = str(workspace)
    if payload.get("workspace_root") and str(payload["workspace_root"]) not in {
        str(host_workspace),
        str(workspace),
    }:
        raise HTTPException(403, detail="员工工作区必须使用服务器配置")
    inputs = without_runtime_identity(payload)
    key = _request_key(inputs, request)
    for field in (
        "idempotency_key",
        "turn_id",
        "session_id",
        "run_id",
        "agent_run_id",
        "task_id",
        "runtime_context",
        "_runtime_context",
        "employee_id",
        "pack_id",
    ):
        inputs.pop(field, None)
    # File readers and the reviewed writer resolve uploads and prior artifact URLs
    # inside their existing actor-bound tool. Other file paths belong to this workspace.
    file_fields = ["output_relpath", "output_path", "template_relpath", "template_path"]
    if employee_id not in {*EMPLOYEE_BY_SUFFIX.values(), WORKBOOK_WRITER}:
        file_fields.extend(("file_path", "path", "excel_path"))
    for field in file_fields:
        raw = inputs.get(field)
        if raw and not (workspace / str(raw)).resolve().is_relative_to(workspace.resolve()):
            raise HTTPException(403, detail="文件不属于当前员工工作区")
    task = str(
        inputs.get("task") or inputs.get("user_request") or inputs.get("action") or employee_id
    )
    # Legacy clients send flat bodies. An exact repeat reads its original receipt.
    if member is None:
        execute = partial(_execute_pack, pack_entry=stem)
        source = "employee_pack"
        key = key or "pack_" + canonical_hash([request.url.path, inputs])
    else:
        mod_id, execute = member
        source = "workflow_mod_employee"
        # The same query can observe new shipment or file state. Only an explicit
        # retry key refers to the previous observation for this mounted member.
        key = "member_" + canonical_hash([mod_id, employee_id, key or uuid.uuid4().hex])
    work = EmployeeWork(
        employee_id=employee_id,
        task=task,
        payload=inputs,
        user_id=int(actor.id),
        tenant_id=int(tenant) if tenant else 0,
        session_id="",
        workspace_root=str(workspace),
        idempotency_key=key,
        runtime_context=context,
    )
    try:
        with owned_tenant_scope(int(tenant)) if tenant else tenant_scope(None):
            receipt = execute_admitted_employee(work, execute, source=source)
    except UnifiedTaskConflictError:
        return JSONResponse(
            {
                "success": False,
                "error_code": "task_idempotency_conflict",
                "data": {"ok": False, "error": "原请求标识已绑定不同任务"},
            },
            status_code=409,
        )
    return _pack_response(receipt, member_result=member is not None)


def build_employee_pack(mod_id: str, stem: str, label: str, backend_dir: str) -> dict[str, Any]:
    """Preserve the pack manifest's registration and discovery contract."""

    def register_fastapi_routes(app, mid: str) -> None:
        router = APIRouter(prefix=f"/api/mod/{mid}", tags=[f"emp-pack-{mid}"])

        @router.get("/employees")
        async def list_employees():
            return {"success": True, "data": [{"id": mod_id, "label": label, "summary": ""}]}

        @router.get("/employees/" + mod_id + "/status")
        async def emp_status():
            return {"success": True, "data": {"employee_id": mod_id, "status": "ready"}}

        @router.post("/employees/" + mod_id + "/run")
        def emp_run(request: Request, payload: dict[str, Any] | None = None):
            return run_employee_pack_request(request, mod_id, stem, payload or {})

        app.include_router(router)
        logger.info("employee_pack routes registered mod_id=%s emp=%s", mid, mod_id)

    def mod_init() -> None:
        logger.info("employee_pack backend init")

    return {
        "EMPLOYEE_ID": mod_id,
        "STEM": stem,
        "LABEL": label,
        "register_fastapi_routes": register_fastapi_routes,
        "mod_init": mod_init,
    }
