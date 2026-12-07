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

    try:
        actor = _bound_actor(context)
    except AgentModAuthorizationError:
        return False
    return (
        actor.role == "admin"
        and actor.tier == "admin"
        and actor.tenant_id is None
        and not context.get("_mod_authorization")
    )


def reserved_employee_child(run: Any, parent: Any) -> bool:
    """Allow a tenantless child only for its sealed platform account and reserved XiaoX call."""
    context = run.metadata.get("runtime_context") or {}
    original = parent.metadata.get("runtime_context") or {}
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
