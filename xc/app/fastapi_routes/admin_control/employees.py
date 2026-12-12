"""LocalEmployees control-plane operations with explicit callback dependencies."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import Body, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from app.application.admin_control.protocols import ErrorPolicy

# Bound an HTTP observer, including time queued for the shared I/O pool. This
# does not cancel the scheduler or promise that a blocked filesystem read ends.
_DUTY_HEALTH_WAIT_SECONDS = 5.0


class LocalEmployees:
    def __init__(self, *, errors: ErrorPolicy) -> None:
        self._errors = errors

    async def local_duty_graph_health(self, request: Request):
        """本机编制图 health（不代理远端 MODstore）。"""
        from app.application.local_duty_graph_health import build_local_duty_graph_health
        from app.fastapi_routes.domains.misc.helpers import _session_id_from_request

        if not _session_id_from_request(request):
            return JSONResponse({"success": False, "message": "请先登录"}, status_code=401)
        state = request.app.state
        worker = getattr(state, "local_duty_graph_health_worker", None)
        if worker is None or worker.done():
            # Share only an in-flight read of process health within this app.
            # Its task owns the original pool token until the real I/O ends.
            worker = asyncio.create_task(run_in_threadpool(build_local_duty_graph_health))
            state.local_duty_graph_health_worker = worker

            def completed(done: asyncio.Task[dict[str, Any]]) -> None:
                if getattr(state, "local_duty_graph_health_worker", None) is done:
                    del state.local_duty_graph_health_worker
                if not done.cancelled() and (error := done.exception()) is not None:
                    self._errors.logger.warning(
                        "local duty graph health read failed",
                        exc_info=(type(error), error, error.__traceback__),
                    )

            worker.add_done_callback(completed)
        try:
            return await asyncio.wait_for(asyncio.shield(worker), _DUTY_HEALTH_WAIT_SECONDS)
        except TimeoutError:
            return JSONResponse(
                {
                    "success": False,
                    "source": "local",
                    "error_code": "duty_graph_health_busy",
                    "message": "编制健康检查繁忙，请稍后重试",
                },
                status_code=503,
                headers={"Retry-After": "1"},
            )

    async def local_employee_cron_jobs(self, request: Request):
        """本机员工定时任务列表（管理端点火状态）。"""
        from app.application.employee_runtime.scheduler import get_employee_cron_jobs

        from .employee_backend import employee_identity, trusted_tenant
        from .employee_execution import _trusted_context

        principal = employee_identity(request)
        if isinstance(principal, JSONResponse):
            return principal
        tenant_id = trusted_tenant(principal.metadata)
        from app.infrastructure.auth.tenant_context import is_platform_admin

        if tenant_id is None and not (
            is_platform_admin(principal.user) and principal.metadata.get("account_kind") == "admin"
        ):
            return JSONResponse({"success": False, "message": "缺少可信租户"}, status_code=403)
        context = _trusted_context(request, int(principal.user.id), tenant_id)
        return {
            "success": True,
            "source": "local",
            "jobs": get_employee_cron_jobs(runtime_context=context),
        }

    async def local_employee_cron_job_run(
        self,
        request: Request,
        job_id: str,
        body: dict[str, Any] = Body(default_factory=dict),
    ):
        """登记或手动触发本机员工定时任务。

        在 `schedule_enabled: true` 的登记请求中，负责人可用
        `notify_on_execution_failure: true` 订阅每个新轮次的已确认执行失败。
        连续两轮因相同原因失败时，每轮各提醒一次。同一轮重启或重复核对不会再次提醒。
        传 `false` 可退订，重新订阅仅对之后登记执行的新轮次生效。
        """
        from app.application.auth_permission_resolver import require_allowed
        from app.application.employee_runtime.scheduler import run_employee_cron_job
        from app.infrastructure.tenant_scope import owned_tenant_scope, tenant_scope
        from app.infrastructure.workspace import workspace_root

        from .employee_backend import employee_identity, trusted_tenant
        from .employee_execution import _trusted_context

        principal = employee_identity(request)
        if isinstance(principal, JSONResponse):
            return principal
        meta, user = principal.metadata, principal.user
        require_allowed(
            user=user,
            account_kind=str(meta.get("account_kind") or getattr(user, "account_kind", "personal")),
            session_meta=meta,
            # Cron executes employee work; reuse the existing employee.invoke policy.
            route="/local/employees/cron/execute",
        )
        tenant_id = trusted_tenant(meta)
        from app.infrastructure.auth.tenant_context import is_platform_admin

        if tenant_id is None and not (
            is_platform_admin(principal.user) and principal.metadata.get("account_kind") == "admin"
        ):
            return JSONResponse({"success": False, "message": "缺少可信租户"}, status_code=403)
        window = {key: body[key] for key in ("effective_start", "effective_end") if key in body}
        if window and body.get("schedule_enabled") is not True:
            return JSONResponse(
                {"success": False, "message": "有效期仅适用于启用定时登记"}, status_code=400
            )
        registration = body.get("schedule_enabled")
        notice = body.get("notify_on_execution_failure")
        result_notice = body.get("notify_on_result_ready")
        if "notify_on_result_ready" in body and (
            registration is not True or type(result_notice) is not bool
        ):
            return JSONResponse(
                {"success": False, "message": "结果提醒须在本人启用的定时登记中明确选择"},
                status_code=400,
            )
        if "notify_on_execution_failure" in body and (
            registration is not True or type(notice) is not bool
        ):
            return JSONResponse(
                {"success": False, "message": "失败提醒须在本人启用的定时登记中明确选择"},
                status_code=400,
            )
        if "monthly_rule" in body and (
            registration is not True or not isinstance(body["monthly_rule"], str)
        ):
            return JSONResponse(
                {"success": False, "message": "月度规则仅供启用登记时确认"}, status_code=400
            )
        if "schedule_rule" in body and (
            registration is not True
            or not isinstance(body["schedule_rule"], str)
            or not body["schedule_rule"]
            or len(body["schedule_rule"]) > 128
        ):
            return JSONResponse(
                {"success": False, "message": "计划摘要仅供启用登记时确认"}, status_code=400
            )
        if "schedule_enabled" in body:
            if type(registration) is not bool:
                return JSONResponse(
                    {"success": False, "message": "schedule_enabled 必须是布尔值"}, status_code=400
                )
            if any(key in body for key in ("task", "input_data", "workspace_root")):
                return JSONResponse(
                    {"success": False, "message": "定时登记不接受单次任务参数"}, status_code=400
                )
            from app.application.employee_runtime.scheduler import set_employee_cron_registration

            with owned_tenant_scope(tenant_id) if tenant_id else tenant_scope(None):
                result = set_employee_cron_registration(
                    job_id,
                    enabled=registration,
                    **({"window": window} if window else {}),
                    **({"monthly_rule": body["monthly_rule"]} if "monthly_rule" in body else {}),
                    **({"schedule_rule": body["schedule_rule"]} if "schedule_rule" in body else {}),
                    **(
                        {"notify_on_result_ready": result_notice}
                        if "notify_on_result_ready" in body
                        else {}
                    ),
                    **({"notify_on_execution_failure": notice} if notice is not None else {}),
                    runtime_context=_trusted_context(request, int(user.id), tenant_id),
                )
            if result.get("error_code") == "invalid_cron_window":
                return JSONResponse(result, status_code=400)
            if result.get("error_code") == "unknown_employee_cron_job":
                return JSONResponse(result, status_code=404)
            if not result.get("success"):
                return JSONResponse(result, status_code=409)
            return result
        raw_input = body.get("input_data")
        if raw_input is not None and not isinstance(raw_input, dict):
            return JSONResponse(
                {"success": False, "message": "input_data 必须是对象"}, status_code=400
            )
        server_workspace = str(workspace_root())
        requested_workspace = str(body.get("workspace_root") or "").strip()
        if requested_workspace and requested_workspace != server_workspace:
            return JSONResponse(
                {"success": False, "message": "员工工作区必须使用服务器配置"},
                status_code=403,
            )
        payload = dict(raw_input or {})
        for reserved in (
            "_runtime_context",
            "runtime_context",
            "_mod_authorization",
            "_actor_authorization",
            "actor_id",
            "owner_id",
            "employee_id",
        ):
            payload.pop(reserved, None)
        user_id = int(user.id)
        sid = principal.session_id
        payload.update(
            user_id=user_id,
            tenant_id=tenant_id,
            session_id=sid,
            workspace_root=server_workspace,
        )
        task = str(body.get("task") or "").strip() or None
        with owned_tenant_scope(tenant_id) if tenant_id else tenant_scope(None):
            result = run_employee_cron_job(
                job_id,
                task=task,
                input_data=payload,
                user_id=user_id,
                workspace_root=server_workspace,
                session_id=sid,
                source="manual",
                runtime_context=_trusted_context(request, user_id, tenant_id),
            )
        if not result.get("success") and "unknown employee cron job" in str(
            result.get("error") or ""
        ):
            return JSONResponse(result, status_code=404)
        return result

    async def local_employee_status(self, request: Request, employee_id: str):
        """本机员工包部署态与执行统计（编制图 Phase2，不代理 MODstore）。"""
        from app.application.local_duty_graph_health import build_local_employee_status
        from app.fastapi_routes.domains.misc.helpers import _session_id_from_request

        if not _session_id_from_request(request):
            return JSONResponse({"success": False, "message": "请先登录"}, status_code=401)
        pid = str(employee_id or "").strip()
        if not pid:
            return JSONResponse({"success": False, "message": "employee_id 必填"}, status_code=400)
        return build_local_employee_status(pid)

    async def local_employee_manifest(self, request: Request, employee_id: str):
        """读本机 mods/_employees/<id>/manifest.json（编制图 LLM/依赖解析）。"""
        from app.application.local_duty_graph_health import read_local_employee_manifest
        from app.fastapi_routes.domains.misc.helpers import _session_id_from_request

        if not _session_id_from_request(request):
            return JSONResponse({"success": False, "message": "请先登录"}, status_code=401)
        pid = str(employee_id or "").strip()
        if not pid:
            return JSONResponse({"success": False, "message": "employee_id 必填"}, status_code=400)
        row = read_local_employee_manifest(pid)
        if not row:
            return JSONResponse(
                {"success": False, "message": f"员工包不存在: {pid}"}, status_code=404
            )
        return row
