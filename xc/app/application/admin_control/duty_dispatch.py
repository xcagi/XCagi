"""Admit a management employee operation to the host's shared Xiaox dispatcher."""

from __future__ import annotations

from typing import Any

from app.application.agent_orchestrator.tool_spec import validate_tool_call
from app.application.agent_orchestrator.unified_task import UnifiedTaskError
from app.mod_sdk.duty_roster import all_planned_duty_employee_ids, load_duty_roster_document


def management_dispatch_target(employee_id: str) -> bool:
    roster = load_duty_roster_document()
    return (
        bool(roster.get("management_skill_owners"))
        and employee_id in all_planned_duty_employee_ids()
    )


def platform_employee_actor(context: dict[str, Any]) -> bool:
    from app.infrastructure.auth.agent_mod_scope import AgentModAuthorizationError, _bound_actor
    from app.infrastructure.auth.tenant_context import is_platform_admin

    try:
        actor = _bound_actor(context)
    except AgentModAuthorizationError:
        return False
    return is_platform_admin(actor) and not context.get("_mod_authorization")


def original_automation_params(run: Any) -> dict[str, Any] | None:
    """Resolve the admitted cron occurrence or verified subscription in its original SQL run."""
    from app.application.employee_runtime.scheduler_canonical import cron_task_correlation
    from app.application.workflow.workflow_types import plan_from_dict
    from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest

    context = run.metadata.get("runtime_context") or {}
    if len(run.steps) != 1 or not platform_employee_actor(context):
        return None
    step = run.steps[0]
    if (step.tool_id, step.action) != ("employee", "execute") or not management_dispatch_target(
        step.params.get("employee_id")
    ):
        return None
    if run.metadata.get("management_cron_dispatch") == canonical_digest(step.params):
        if cron_task_correlation(run, context, plan_from_dict(run.metadata.get("plan"))):
            return step.params
    if context.get("source") == "employee_trigger" and context.get("_employee_event_binding"):
        from app.application.employee_runtime.triggers import queued_employee_event_allowed

        if queued_employee_event_allowed(context, step.params):
            return step.params
    return None


def dispatch_automation(params: dict, context: dict) -> dict | None:
    if context.get("source") not in {
        "employee_cron",
        "employee_trigger",
    } or not management_dispatch_target(params.get("employee_id")):
        return None
    from app.application.agent_orchestrator.run_repository import get_agent_run_repository

    run = get_agent_run_repository().get(str(context.get("run_id") or ""))
    if run is None or original_automation_params(run) != params:
        if params.get(
            "employee_id"
        ) == "user-customer-service-officer" and not platform_employee_actor(context):
            return None
        return {
            "success": False,
            "execution_state": "blocked",
            "error_code": "original_automation_call_unavailable",
        }
    step = run.steps[0]
    if step.step_id != context.get("step_id") or not any(
        call.call_id == context.get("call_id")
        and call.step_id == step.step_id
        and call.params == params
        for call in run.tool_calls
    ):
        return {
            "success": False,
            "execution_state": "blocked",
            "error_code": "original_automation_call_unavailable",
        }
    receipt = dispatch_management_employee(
        params, {**context, "parent_run_id": run.run_id, "turn_id": str(context["call_id"])}
    )
    if receipt.get("error_code") or not receipt.get("run_id"):
        return {**receipt, "success": False}
    return {
        **receipt,
        "success": False,
        "agent_run_id": receipt["run_id"],
        "execution_state": receipt.get("execution_state") or "queued",
    }


def reserved_employee_child(run: Any, parent: Any) -> bool:
    """Allow a tenantless child only for its sealed platform account and reserved XiaoX call."""
    context = run.metadata.get("runtime_context") or {}
    original = parent.metadata.get("runtime_context") or {}
    if run.metadata.get("management_dispatch_sha256") and original.get("source") in {
        "employee_cron",
        "employee_trigger",
    }:
        from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest

        selected = original_automation_params(parent)
        return bool(
            selected
            and run.intent == "xiaox.runtime"
            and context.get("parent_run_id") == parent.run_id
            and context.get("_actor_authorization") == original.get("_actor_authorization")
            and (run.metadata.get("_xiaox_input_data") or {}).get("employee_call") == selected
            and run.metadata["management_dispatch_sha256"] == canonical_digest(selected)
        )
    if (
        len(run.steps) != 1
        or parent.metadata.get("runtime_type") != "xiaox"
        or context.get("source") != "xiaox_runtime"
    ):
        return False
    step = run.steps[0]
    if (step.tool_id, step.action) != ("employee", "execute") or not management_dispatch_target(
        step.params.get("employee_id")
    ):
        return False
    calls = (parent.metadata.get("xiaox_runtime") or {}).get("calls") or {}
    return (
        context.get("_actor_authorization") == original.get("_actor_authorization")
        and platform_employee_actor(context)
        and any(
            row.get("child_task_id") == context.get("task_id")
            and row.get("child_run_id") in (None, "", run.run_id)
            and (row.get("tool_id"), row.get("action"), row.get("params"))
            == (step.tool_id, step.action, step.params)
            for row in calls.values()
        )
    )


def dispatch_management_employee(
    params: dict[str, Any], context: dict[str, Any], *, task_id: str | None = None
) -> dict[str, Any]:
    from app.application.agent_orchestrator.tool_permission import actor_tool_denial, redact
    from app.application.agent_runtime.gateway import run_runtime_task
    from app.application.employee_runtime.tool_scope import host_employee_denial
    from app.mod_sdk.product_plane import employee_execution_block_reason

    employee_id = params.get("employee_id")
    payload = params.get("input", {})
    if (
        not isinstance(employee_id, str)
        or not management_dispatch_target(employee_id)
        or not isinstance(payload, dict)
        or set(params) - {"employee_id", "task", "input"}
    ):
        raise UnifiedTaskError("管理端派工需要正式员工、任务和业务输入")
    if redact(params) != params:
        raise UnifiedTaskError("管理端技能输入包含凭据，请使用宿主凭据引用")
    if {
        "assignments",
        "write_token",
        "approval_token",
        "approved_write",
        "allow_write",
    } & payload.keys():
        raise UnifiedTaskError("管理端派工不接受嵌套派工或通过业务输入批准写入")
    skill = payload.get("management_skill_id")
    if skill is not None and (
        not isinstance(skill, str)
        or load_duty_roster_document()["management_skill_owners"].get(skill) != employee_id
    ):
        raise UnifiedTaskError("技能未登记在指定正式员工名下")
    validation = validate_tool_call("employee", "execute", params)
    if not validation.ok:
        raise UnifiedTaskError(validation.message or "员工派工参数无效")
    if not platform_employee_actor(context):
        return {
            "ok": False,
            "error_code": "employee_host_admin_required",
            "error": "管理端派工需要有效的平台管理员身份",
            "execution_state": "blocked",
        }
    if blocked := employee_execution_block_reason(employee_id):
        return {
            "ok": False,
            "error_code": "employee_product_plane_blocked",
            "error": blocked,
            "execution_state": "blocked",
        }
    denial = host_employee_denial([employee_id], payload, context) or actor_tool_denial(
        "employee", "execute", context, params
    )
    if denial:
        return {**denial, "ok": False, "execution_state": "blocked"}
    return run_runtime_task(
        task=params["task"],
        system_prompt=(
            "你是管理端小X。使用原请求 employee_call 中的正式员工、技能和业务输入完成派工。"
            "按原任务处理审批和恢复，依据员工回执和独立验收报告结果。"
        ),
        runtime_context=context,
        input_data={"employee_call": params},
        allowed_actions=["employee.execute"],
        completion_mode="business",
        start_queued=True,
        _task_id=task_id,
        _management_dispatch=True,
    )
