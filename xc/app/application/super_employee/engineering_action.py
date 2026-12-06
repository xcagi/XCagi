"""Bind repository development to the approved administrator's durable tool call."""

from __future__ import annotations

import hashlib
import os
from typing import Any

from app.application.agent_orchestrator.approval_grant import (
    approval_scope_matches,
    authorization_scope_hash,
)
from app.application.workspaces import WorkspaceError
from app.domain.app_pure.execution_scope import FACTORY_TOKEN_ENV
from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest
from app.utils.operational_errors import RECOVERABLE_ERRORS


def _denied(code: str, message: str) -> dict[str, Any]:
    return {
        "success": False,
        "reason": code,
        "error_code": code,
        "message": message,
        "execution_state": "not_started",
        "retryable": False,
    }


def engineering_denial(
    context: dict[str, Any], params: dict[str, Any] | None = None
) -> dict[str, Any] | None:
    from app.infrastructure.auth.agent_mod_scope import (
        AgentModAuthorizationError,
        _bound_actor,
        company_control_session,
    )
    from app.mod_sdk.product_plane import is_enterprise_client_plane
    from app.node_role import passive_node_enabled

    try:
        actor = _bound_actor(context)
    except (AgentModAuthorizationError,) + RECOVERABLE_ERRORS:
        return _denied("engineering_admin_required", "工程任务需要有效的平台管理员登录会话")
    if (
        not company_control_session(context["_actor_authorization"])
        or actor.tenant_id is not None
        or context.get("tenant_id")
        or context.get("mod_id")
        or context.get("active_mod_id")
        or context.get("_mod_authorization")
        or is_enterprise_client_plane()
        or passive_node_enabled()
    ):
        return _denied("engineering_admin_required", "工程任务仅限主运行端的平台管理员")
    if not os.environ.get(FACTORY_TOKEN_ENV, "").strip():
        return _denied("engineering_factory_disabled", "宿主尚未配置工厂执行权限")
    if (
        params
        and params.get("open_pr") is True
        and (params.get("publish") is not True or params.get("operation", "change") != "change")
    ):
        return _denied(
            "engineering_pr_requires_publish", "创建草稿 PR 需要在同一变更任务中批准推送"
        )
    return None


def matches_reserved_engineering_child(run: Any, parent: Any) -> bool:
    """Match one tenantless management action to the original Xiaox call already reserved in SQL."""
    context = run.metadata.get("runtime_context") or {}
    if (
        context.get("source") != "xiaox_runtime"
        or parent.metadata.get("runtime_type") != "xiaox"
        or len(run.steps) != 1
        or (run.steps[0].tool_id, run.steps[0].action) != ("super_employee", "develop")
    ):
        return False
    calls = (parent.metadata.get("xiaox_runtime") or {}).get("calls") or {}
    return any(
        row.get("child_task_id") == context.get("task_id")
        and row.get("child_run_id") in (None, "", run.run_id)
        and (row.get("tool_id"), row.get("action"), row.get("params"))
        == ("super_employee", "develop", run.steps[0].params)
        for row in calls.values()
    ) and all(
        engineering_denial(candidate) is None
        for candidate in (context, parent.metadata.get("runtime_context") or {})
    )


def engineering_approval_scope(workspace_id: str) -> dict[str, Any]:
    from app.application.super_employee.engineering import engineering_workspace_binding

    token = os.environ.get(FACTORY_TOKEN_ENV, "").strip()
    if not token:
        raise ValueError("factory capability unavailable")
    try:
        workspace = engineering_workspace_binding(workspace_id)
    except WorkspaceError as exc:
        raise ValueError("registered workspace unavailable") from exc
    return {
        "workspace": workspace,
        "factory_credential_sha256": hashlib.sha256(token.encode()).hexdigest(),
    }


def engineering_request_id(run, step, call) -> str:
    return canonical_digest([run.run_id, step.step_id, call.call_id])


def original_engineering_call(run, step, call, context: dict[str, Any]) -> bool:
    if run is None or step is None or call is None:
        return False
    return (
        run.user_id == str(context.get("user_id"))
        and context.get("run_id") == run.run_id
        and context.get("step_id") == step.step_id
        and (call.step_id, call.node_id, call.tool_id, call.action, call.params)
        == (step.step_id, step.node_id, "super_employee", "develop", step.params)
        and (step.tool_id, step.action) == ("super_employee", "develop")
        and authorization_scope_hash(context)
        == authorization_scope_hash(run.metadata.get("runtime_context") or {})
    )


def _approved_request(params: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    from app.application.agent_orchestrator.run_models import active_plan_steps
    from app.application.agent_orchestrator.run_repository import get_agent_run_repository
    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
    from app.application.agent_orchestrator.task_background import task_execution_context
    from app.application.agent_orchestrator.tool_permission import actor_tool_denial

    denied = actor_tool_denial("super_employee", "develop", context, params)
    if denied is not None:
        return denied
    repository = get_agent_run_repository()
    if not isinstance(repository, SQLAlchemyAgentRunRepository):
        return _denied("durable_storage_required", "工程任务需要持久化的原任务记录")
    run = repository.get(str(context.get("run_id") or ""))
    if run is None:
        return _denied("engineering_approval_required", "未找到原工程任务")
    parent_id = (run.metadata.get("runtime_context") or {}).get("parent_run_id")
    for run_id in (run.run_id, parent_id):
        if run_id:
            control = repository.latest_task_control(run_id)
            if (
                control
                and control.action in {"pause", "cancel"}
                and control.status in {"requested", "applied"}
            ):
                return _denied("engineering_stopped", "原工程任务已暂停或取消")
    step = next((s for s in active_plan_steps(run) if s.step_id == context.get("step_id")), None)
    call = next((c for c in run.tool_calls if c.call_id == context.get("call_id")), None)
    if not (
        original_engineering_call(run, step, call, context)
        and run.status == step.status == call.status == "running"
        and step.params == params
        and context.get("node_id") == step.node_id
        and context.get("input_sha256") == canonical_digest(params)
        and context.get("idempotency_key") == task_execution_context(run, step)["idempotency_key"]
        and (run.metadata.get("approval_receipt") or {}).get("approved_by") == run.user_id
        and approval_scope_matches(run, step)
    ):
        return _denied(
            "engineering_approval_required", "工程执行需要原任务中与项目、参数一致的审批"
        )
    try:
        scope = engineering_approval_scope(params["workspace_id"])
    except (WorkspaceError,) + RECOVERABLE_ERRORS:
        return _denied("engineering_workspace_changed", "已审批项目的执行环境已变化")
    if canonical_digest(scope) != run.metadata["approval_receipt"].get("development_scope_sha256"):
        return _denied("engineering_workspace_changed", "已审批项目的执行环境已变化")
    return {
        "request_id": engineering_request_id(run, step, call),
        "workspace": scope["workspace"],
        "scope_sha256": canonical_digest(scope),
        "grant_id": run.metadata["approval_receipt"].get("grant_id"),
    }


def engineering_approval_preview(params: dict[str, Any]) -> str:
    if params.get("open_pr"):
        delivery = "推送任务分支并创建 GitHub 草稿 PR"
    elif params.get("publish"):
        delivery = "推送任务分支至 origin"
    elif params.get("operation") == "verify":
        delivery = "验证现有提交"
    else:
        delivery = "仅保存本地任务分支"
    preview = f"软件工程 · {params['workspace_id']} · {delivery}\n{params['task']}"
    if "patch" in params:
        preview += "\n原始代码补丁：\n" + params["patch"]
    return preview


def execute_development(params: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    from app.application.super_employee.engineering import run_engineering

    original = _approved_request(params, context)
    if "error_code" in original:
        return original

    def before_publish() -> None:
        # A queued cancellation, revoked session or rotated host credential can arrive
        # while the editor or project checks are running. Re-read SQL at each external effect.
        if _approved_request(params, context) != original:
            raise PermissionError("发布前原工程审批、项目或登录授权已变化")

    return run_engineering(
        workspace_id=params["workspace_id"],
        task=params["task"],
        operation=params.get("operation", "change"),
        publish=params.get("publish", False),
        open_pr=params.get("open_pr", False),
        request_id=original["request_id"],
        expected_binding=original["workspace"],
        before_publish=before_publish,
        patch=params.get("patch"),
    )
