"""Bind repository development to the approved administrator's durable tool call."""

from __future__ import annotations

import hashlib
import os
import re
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
    if params and params.get("operation") in {"publish_issue", "close_issue"}:
        operation = params["operation"]
        ticket_id = params.get("ticket_id")
        if (
            type(ticket_id) is not int
            or not 0 < ticket_id < 2**63
            or params.get("open_pr", False) is not False
            or params.get("publish", False) is not False
            or "patch" in params
            or "revision" in params
            or (
                operation == "publish_issue"
                and (
                    not isinstance(params.get("public_title"), str)
                    or not 5 <= len(params["public_title"]) <= 180
                    or not isinstance(params.get("public_body"), str)
                    or not 30 <= len(params["public_body"]) <= 10000
                    or "expected_issue_number" in params
                )
            )
            or (
                operation == "close_issue"
                and (
                    type(params.get("expected_issue_number")) is not int
                    or params["expected_issue_number"] <= 0
                    or "public_title" in params
                    or "public_body" in params
                )
            )
        ):
            return _denied(
                "engineering_issue_parameters_invalid", "须指定原工单及精确公开摘要或原Issue编号"
            )
        return None
    if params and any(
        key in params for key in ("public_title", "public_body", "expected_issue_number")
    ):
        return _denied("engineering_issue_parameters_invalid", "Issue字段仅用于原Issue操作")
    if params and ("ticket_id" in params or "revision" in params):
        ticket_id = params.get("ticket_id")
        revision = params.get("revision")
        if (
            type(ticket_id) is not int
            or not 0 < ticket_id < 2**63
            or params.get("open_pr") is not True
            or params.get("publish") is not True
            or params.get("operation", "change") != "change"
            or not params.get("patch")
            or (
                "revision" in params
                and (
                    not isinstance(revision, dict)
                    or set(revision) != {"prior_run_id", "expected_head_sha", "expected_pr_number"}
                    or not isinstance(revision["prior_run_id"], str)
                    or not 0 < len(revision["prior_run_id"]) <= 128
                    or not isinstance(revision["expected_head_sha"], str)
                    or not re.fullmatch(r"[0-9a-f]{40}", revision["expected_head_sha"])
                    or type(revision["expected_pr_number"]) is not int
                    or revision["expected_pr_number"] <= 0
                )
            )
        ):
            return _denied(
                "engineering_ticket_revision_invalid", "须指定原工单、限定补丁以及准确草稿PR身份"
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
    owner = parent.metadata.get("runtime_context") or {}
    if owner.get("employee_id") == "top-architect" and owner.get("source") == "employee_runtime":
        from app.application.super_employee.engineering_candidate import local_development

        if not local_development(run.steps[0].params):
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


def _verified_child_call(repository, parent, child_id, tool, action):
    """Read the immutable matching original reservation and independently accepted step."""
    from app.application.agent_orchestrator.result_verification import _accepted_report_valid

    if not isinstance(child_id, str) or not child_id:
        return None
    child = repository.get(child_id)
    if child is None or child.status != "completed" or child.user_id != parent.user_id:
        return None
    child_ctx = child.metadata.get("runtime_context") or {}
    parent_ctx = parent.metadata.get("runtime_context") or {}
    if (
        child_ctx.get("parent_run_id") != parent.run_id
        or child_ctx.get("_actor_authorization") != parent_ctx.get("_actor_authorization")
        or any(
            child_ctx.get(key) != parent_ctx.get(key)
            for key in ("tenant_id", "mod_id", "_mod_authorization")
        )
        or len(child.steps) != 1
    ):
        return None
    step = child.steps[0]
    if (step.tool_id, step.action) != (tool, action) or step.status != "completed":
        return None
    rows = (parent.metadata.get("xiaox_runtime") or {}).get("calls") or {}
    if not any(
        row.get("child_run_id") == child_id
        and row.get("child_task_id") == child_ctx.get("task_id")
        and (row.get("tool_id"), row.get("action"), row.get("params"))
        == (tool, action, step.params)
        for row in rows.values()
    ):
        return None
    calls = [
        call
        for call in child.tool_calls
        if (
            call.step_id == step.step_id
            and call.node_id == step.node_id
            and call.status == "completed"
            and (call.tool_id, call.action, call.params) == (tool, action, step.params)
        )
    ]
    if len(calls) != 1 or not _accepted_report_valid(child, step, calls[0]):
        return None
    return child, step, calls[0]


def _ticket_read(repository, parent, ticket_id, context, *, historical=False):
    """Only the same parent's verified original assignment permits ticket development."""
    from app.application.admin_control.solution_reception import _direct_readonly_fact
    from app.application.employee_runtime.engineering_ticket import (
        _checked_snapshot,
        engineering_ticket_action,
        verify_ticket_receipt,
    )

    rows = (parent.metadata.get("xiaox_runtime") or {}).get("calls") or {}
    for row in reversed(list(rows.values())):
        params = row.get("params") or {}
        if (
            (row.get("tool_id"), row.get("action")) != ("employee", "execute")
            or not engineering_ticket_action(params.get("employee_id"), params.get("input"))
            or params["input"]["architecture"]["ticket_id"] != ticket_id
        ):
            continue
        observed = _verified_child_call(
            repository, parent, row.get("child_run_id"), "employee", "execute"
        )
        if observed:
            _, step, call = observed
            fact = _direct_readonly_fact(step.params, call.output)
            if not fact:
                continue
            if historical:
                try:
                    current = _checked_snapshot(fact.get("ticket"), ticket_id)
                except (ValueError, TypeError):
                    continue
            else:
                current = verify_ticket_receipt(step.params, call.output, context)
            if current and current["can_prepare_repair"] is True:
                from app.application.super_employee.engineering_ticket_issue import (
                    public_issue_candidate,
                )

                if fact.get("issue_candidate") == public_issue_candidate(current):
                    return {"ticket": current, "issue_candidate": fact["issue_candidate"]}
                # Older V2 receipts may be used for draft PR, but not Issue publication.
                return {"ticket": current, "issue_candidate": None}
    return None


def _candidate_proposal(repository, parent, params):
    from app.application.super_employee.engineering_candidate import (
        engineering_candidate_action,
        verified_candidate,
    )

    rows = (parent.metadata.get("xiaox_runtime") or {}).get("calls") or {}
    for row in reversed(list(rows.values())):
        old = row.get("params") or {}
        if (
            (row.get("tool_id"), row.get("action")) != ("employee", "execute")
            or not engineering_candidate_action(old.get("employee_id"), old.get("input"))
            or old["input"]["architecture"]["ticket_id"] != params["ticket_id"]
        ):
            continue
        observed = _verified_child_call(
            repository, parent, row.get("child_run_id"), "employee", "execute"
        )
        if observed:
            _, step, call = observed
            candidate = verified_candidate(step.params, call.output)
            if candidate == params:
                return candidate
    return None


def _historical_engineering_approval(repository, child, step, call):
    """Original consumed grant remains evidence after an authorized main merge."""
    from app.application.agent_orchestrator.approval_grant import (
        _params_hash,
        execution_scope_claims,
    )
    from app.db.models.agent_approval import AgentApprovalConsumption

    receipt = child.metadata.get("approval_receipt") or {}
    scope = execution_scope_claims(
        child.metadata.get("runtime_context") or {}, step.tool_id, step.action
    )
    if (
        receipt.get("approved_by") != child.user_id
        or receipt.get("step_id") != step.step_id
        or receipt.get("tool_id") != step.tool_id
        or receipt.get("action") != step.action
        or receipt.get("params_sha256") != _params_hash(step)
        or any(receipt.get(key) != value for key, value in scope.items())
        or not isinstance(receipt.get("development_scope_sha256"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", receipt["development_scope_sha256"])
        or not isinstance(receipt.get("grant_id"), str)
        or call.output.get("request_id") != engineering_request_id(child, step, call)
    ):
        return False
    with repository.transaction(read_only=True) as db:
        consumed = db.get(AgentApprovalConsumption, receipt["grant_id"])
        return bool(
            consumed and consumed.run_id == child.run_id and consumed.step_id == step.step_id
        )


def _prior_issue(repository, parent, params):
    rows = (parent.metadata.get("xiaox_runtime") or {}).get("calls") or {}
    for row in rows.values():
        old = row.get("params") or {}
        if (
            (row.get("tool_id"), row.get("action")) == ("super_employee", "develop")
            and old.get("operation") == "publish_issue"
            and old.get("ticket_id") == params["ticket_id"]
            and old.get("workspace_id") == params["workspace_id"]
        ):
            observed = _verified_child_call(
                repository, parent, row.get("child_run_id"), "super_employee", "develop"
            )
            if observed:
                child, step, call = observed
                if (
                    matches_reserved_engineering_child(child, parent)
                    and _historical_engineering_approval(repository, child, step, call)
                    and call.output.get("success") is True
                    and call.output.get("operation") == "publish_issue"
                    and call.output.get("ticket_id") == params["ticket_id"]
                    and call.output.get("issue_number") == params["expected_issue_number"]
                ):
                    return call.output
    return None


def _prior_draft(repository, parent, params):
    revision = params["revision"]
    observed = _verified_child_call(
        repository, parent, revision["prior_run_id"], "super_employee", "develop"
    )
    if not observed:
        return None
    prior, step, call = observed
    old = call.output
    if (
        not matches_reserved_engineering_child(prior, parent)
        or (prior.metadata.get("approval_receipt") or {}).get("approved_by") != prior.user_id
        or not approval_scope_matches(prior, step)
        or step.params.get("ticket_id") != params["ticket_id"]
        or step.params.get("workspace_id") != params["workspace_id"]
        or step.params.get("publish") is not True
        or step.params.get("open_pr") is not True
        or old.get("ticket_id") != params["ticket_id"]
        or old.get("commit") != revision["expected_head_sha"]
        or (old.get("pull_request") or {}).get("number") != revision["expected_pr_number"]
        or old.get("success") is not True
        or old.get("published") is not True
        or old.get("request_id") != engineering_request_id(prior, step, call)
    ):
        return None
    return {
        "request_id": engineering_request_id(prior, step, call),
        "result": old,
        "patch": step.params.get("patch"),
        "revision": step.params.get("revision"),
    }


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
    result = {
        "request_id": engineering_request_id(run, step, call),
        "workspace": scope["workspace"],
        "scope_sha256": canonical_digest(scope),
        "grant_id": run.metadata["approval_receipt"].get("grant_id"),
    }
    parent = repository.get(str(parent_id or "")) if parent_id else None
    owner = (parent.metadata.get("runtime_context") or {}) if parent else {}
    if any(c.get("employee_id") == "top-architect" and c.get("_employee_gate_contract")
           for c in (run.metadata.get("runtime_context") or {}, owner)):
        from app.application.super_employee.engineering_candidate import architect_patch_scope

        if not architect_patch_scope(params, scope["workspace"]["root"]):
            return _denied("engineering_employee_scope_changed", "原岗位工作区范围不包含本次变更")
    if "ticket_id" in params:
        if (
            parent is None
            or not matches_reserved_engineering_child(run, parent)
            or not (
                ticket_read := _ticket_read(
                    repository,
                    parent,
                    params["ticket_id"],
                    context,
                    historical=params.get("operation") == "close_issue",
                )
            )
        ):
            return _denied(
                "engineering_ticket_unbound", "须在同一原任务先读取已受理且当前仍指派的真实工单"
            )
        result["ticket_read"] = ticket_read
        if params.get("operation", "change") != "publish_issue":
            proposal = _candidate_proposal(repository, parent, params)
            if not proposal:
                return _denied(
                    "engineering_employee_candidate_unbound",
                    "需要同一原任务真实研发员工已核验的同工单候选",
                )
            result["employee_candidate"] = proposal
        if params.get("operation") == "publish_issue":
            candidate = ticket_read["issue_candidate"]
            if not candidate or any(
                params.get(key) != candidate[key]
                for key in ("ticket_id", "public_title", "public_body", "operation")
            ):
                return _denied(
                    "engineering_public_summary_unbound",
                    "公开摘要必须与原研发员工已核验脱敏候选完全一致",
                )
        if params.get("operation") == "close_issue":
            prior_issue = _prior_issue(repository, parent, params)
            if prior_issue is None:
                return _denied("engineering_issue_unbound", "仅可关闭同一原任务已核验的原技术Issue")
            result["prior_issue"] = prior_issue
        if "revision" in params:
            prior = _prior_draft(repository, parent, params)
            if prior is None:
                return _denied(
                    "engineering_prior_draft_unverified", "原工单草稿PR、上次批准或当前HEAD无法核实"
                )
            result["revision_source"] = prior
    return result


def engineering_approval_preview(params: dict[str, Any]) -> str:
    if params.get("operation") == "publish_issue":
        delivery = f"工单 {params['ticket_id']} · 确认公开脱敏技术 Issue\n{params['public_title']}\n{params['public_body']}"
    elif params.get("operation") == "close_issue":
        delivery = (
            f"工单 {params['ticket_id']} · 确认关闭原技术 Issue #{params['expected_issue_number']}"
        )
    elif params.get("revision"):
        r = params["revision"]
        delivery = f"工单 {params['ticket_id']} · 修订原草稿 PR #{r['expected_pr_number']}（HEAD {r['expected_head_sha']}）"
    elif params.get("open_pr"):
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

    if params.get("operation") in {"publish_issue", "close_issue"}:
        from app.application.super_employee.engineering_ticket_issue import execute_ticket_issue

        return execute_ticket_issue(params, context, original, before_publish)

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
        ticket_id=params.get("ticket_id"),
        revision=params.get("revision"),
        revision_source=original.get("revision_source"),
    )


def verify_superseded_draft(run, step, call, output, context):
    """Verify old local evidence only if the exact approved descendant is now live."""
    from app.application.agent_orchestrator.run_repository import get_agent_run_repository
    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
    from app.application.super_employee.engineering import verify_engineering

    repository = get_agent_run_repository()
    ticket_id = step.params.get("ticket_id")
    if not isinstance(repository, SQLAlchemyAgentRunRepository) or not ticket_id:
        return False
    parent_id = (run.metadata.get("runtime_context") or {}).get("parent_run_id")
    parent = repository.get(str(parent_id or ""))
    if parent is None or not matches_reserved_engineering_child(run, parent):
        return False
    rows = (parent.metadata.get("xiaox_runtime") or {}).get("calls") or {}
    visited = set()
    for _ in range(32):
        if run.run_id in visited or not matches_reserved_engineering_child(run, parent):
            return False
        visited.add(run.run_id)
        params = step.params
        verify = {
            "workspace_id": params["workspace_id"],
            "request_id": engineering_request_id(run, step, call),
            "result": output,
            "publish": True,
            "open_pr": True,
            "patch": params.get("patch"),
            "ticket_id": ticket_id,
            "revision": params.get("revision"),
        }
        if len(visited) > 1 and verify_engineering(**verify):
            return True
        if not verify_engineering(**verify, historical=True):
            return False
        successors = []
        for row in rows.values():
            successor_params = row.get("params") or {}
            revision = successor_params.get("revision") or {}
            if (
                (row.get("tool_id"), row.get("action")) != ("super_employee", "develop")
                or successor_params.get("ticket_id") != ticket_id
                or successor_params.get("workspace_id") != params["workspace_id"]
                or revision.get("prior_run_id") != run.run_id
                or revision.get("expected_head_sha") != output.get("commit")
                or revision.get("expected_pr_number")
                != (output.get("pull_request") or {}).get("number")
            ):
                continue
            observed = _verified_child_call(
                repository, parent, row.get("child_run_id"), "super_employee", "develop"
            )
            if observed is None:
                continue
            child, child_step, child_call = observed
            actual = child_call.output
            if (
                not _historical_engineering_approval(repository, child, child_step, child_call)
                or actual.get("prior_request_id") != verify["request_id"]
                or actual.get("base_commit") != output["commit"]
                or (actual.get("pull_request") or {}).get("url")
                != (output.get("pull_request") or {}).get("url")
                or actual.get("published_branch") != (output.get("pull_request") or {}).get("head")
            ):
                return False
            successors.append(observed)
        if len(successors) != 1:
            return False
        run, step, call = successors[0]
        output = call.output
    return False
