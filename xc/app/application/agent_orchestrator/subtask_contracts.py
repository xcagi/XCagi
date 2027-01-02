"""AgentRun child contracts bind proposals to host authority, ToolSpec and SQL admission."""

from __future__ import annotations

import copy
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, cast

import xcagi_core

from app.application.agent_orchestrator import task_context, task_models
from app.domain.task_lifecycle import agent_runtime_contract as goals
from app.domain.task_lifecycle import budget as costs
from app.domain.task_lifecycle.subtask_contract import (
    SubtaskContract,
    SubtaskContractError,
    freeze_contract,
    schema_check_scope,
    validate_contract,
    validate_contract_input,
)

CONTRACT_KEY = "subtask_contract"


def _workspace(run: Any) -> dict[str, str]:
    context = run.metadata.get("runtime_context") or {}
    normalized = task_context.build_task_context(run, context)
    return {
        "workspace_id": str(normalized.get("workspace_id") or normalized["task_id"]),
        "path": str(normalized.get("workspace_path") or context.get("workspace_root") or ""),
        "isolation": str(normalized.get("isolation") or "business_workspace"),
    }


def parent_goal_digest(parent: Any) -> str:
    original = parent.metadata.get("runtime_goal_contract")
    goal = goals.validate_goal_contract(original) if original else goals.build_goal_contract(parent)
    # A frozen goal is not a seal over an arbitrary replacement run message.
    if goal["request"]["text"] != parent.message:
        raise SubtaskContractError("parent_goal_changed", "父任务原始目标已改变")
    answers = goals.goal_answers(parent)
    digest = goal["digest"]
    return goals.canonical_digest({"goal": digest, "answers": answers}) if answers else digest


def contract_allowed_actions(run: Any, proposed: list[str] | None) -> list[str] | None:
    """Restore a current employee catalogue inside the frozen original ceiling."""
    saved = run.metadata.get(CONTRACT_KEY)
    if saved is None:
        return proposed
    contract = validate_contract(saved)
    if proposed is not None and not set(contract.allowed_actions).issubset(proposed):
        raise SubtaskContractError("subtask_capability_missing", "原子任务所需能力已不可用")
    scope = xcagi_core.subtask_actions([], contract.required_capabilities, [], contract.allowed_actions)
    if scope is None:
        raise SubtaskContractError("subtask_capability_missing", "原合同所需能力不在冻结权限内")
    return scope[0]


def _scope(run: Any) -> tuple[str, str, str]:
    return str(run.user_id), task_models.tenant_id_of_run(run), task_models.mod_id_of_run(run)


def _architect_dependencies(run, parent, read):
    """Match a release dependency graph or a local work order to its original approved SQL call."""
    saved = run.metadata.get("runtime_context") or {}
    if saved.get("employee_id") != "top-architect" or not saved.get("step_id"):
        return False
    from pathlib import Path

    from app.application.admin_control.duty_dispatch import reserved_employee_child
    from app.application.agent_orchestrator.approval_grant import approval_scope_matches
    from app.application.agent_orchestrator.run_repository import get_agent_run_repository
    from app.application.agent_orchestrator.task_background import task_execution_context
    from app.application.employee_runtime.orchestrator import (
        CollaborationGraph, CollaborationPlanError, EmployeeOrchestrator, _add_packs,
        _assignment_lineage, _bound_plan_id, list_installed_pack_records,
    )
    from app.application.workflow.workflow_types import plan_to_dict
    from app.mod_sdk.employee_pack_locations import admin_employee_pack_root

    original = parent.metadata.get("runtime_context") or {}
    step, call = saved_employee_call(parent, saved.get("step_id"))
    registered = ((parent.metadata.get("child_results") or {}).get(run.run_id) or {}).get("contract_digest")
    if not (call and len(parent.steps) == 1 and step.params.get("employee_id") == saved["employee_id"]
            and saved.get("call_id") == call.call_id and call.params == step.params
            and call.node_id == step.node_id == saved.get("node_id") and saved.get("run_id") == parent.run_id
            and (parent.status == step.status == call.status == "running" or (
                call.status == step.status == "completed" and registered
                and registered == (run.metadata.get(CONTRACT_KEY) or {}).get("digest")))
            and (step.tool_id, step.action) == (call.tool_id, call.action) == ("employee", "execute")
            and (parent.metadata.get("approval_receipt") or {}).get("approved_by") == parent.user_id
            and approval_scope_matches(parent, step) and run.message == step.params.get("task")
            and saved.get("parent_run_id") == parent.run_id
            and not saved.get("_employee_assignment_plan") and not saved.get("_tool_approval_scope")
            and xcagi_core.employee_authority_matches(saved, original, False)):
        return False
    root = (read or get_agent_run_repository().get)(str(original.get("parent_run_id") or ""))
    if not (root and _scope(root) == _scope(parent) and reserved_employee_child(parent, root)
            and any(row.get("child_run_id") == parent.run_id and row.get("params") == step.params
                    and row.get("child_task_id") == original.get("task_id")
                    for row in (root.metadata.get("xiaox_runtime") or {}).get("calls", {}).values())
            and ("management_dispatch_sha256" not in root.metadata
                 or root.metadata["management_dispatch_sha256"] == goals.canonical_digest(step.params))):
        return False
    if saved.get("employee_collaboration_run") is not True:
        from app.application.super_employee.engineering_candidate import local_engineering_plan, native_engineering_run

        try:
            if (saved.get("idempotency_key") != task_execution_context(parent, step)["idempotency_key"]
                    or not xcagi_core.employee_authority_matches(saved, original, True)):
                return False
            if run.metadata.get("runtime_type") == "xiaox":
                return not step.params.get("input") and native_engineering_run(run, saved)
            return local_engineering_plan(run, saved, xcagi_core.employee_payload(step.params), call)
        except (ValueError, OSError):
            return False
    if run.metadata.get("runtime_type") == "xiaox":
        return False
    context = dict(original, **task_execution_context(parent, step), run_id=parent.run_id,
                   step_id=step.step_id, node_id=step.node_id)
    try:
        graph = CollaborationGraph()
        if directory := admin_employee_pack_root():
            _add_packs(graph, [pack for pack in list_installed_pack_records()
                               if Path(pack["pack_dir"]) == directory.resolve() / pack["pack_id"]])
        plan = EmployeeOrchestrator(graph).build_plan(
            saved["employee_id"], run.message, include_root=False, runtime_context=context,
        )
    except (CollaborationPlanError, ValueError, OSError):
        return False
    if not plan or run.plan_id != _bound_plan_id(plan, context):
        return False
    snapshot = run.metadata.get("plan") or {}
    expected = {node.node_id: node for node in plan.nodes}
    fields = ("tool_id", "action", "params", "depends_on", "risk", "idempotent")
    return (
        snapshot.get("plan_id") == run.plan_id and snapshot.get("nodes") == plan_to_dict(plan)["nodes"]
        and xcagi_core.employee_assignment_scope_matches(
            saved, context, _assignment_lineage(run.plan_id, parent.run_id, context),
            snapshot.get("metadata") or {}, plan.metadata,
        )
        and len(expected) == len(run.steps) and expected.keys() == {s.node_id for s in run.steps}
        and all(getattr(s, key) == getattr(expected[s.node_id], key) for s in run.steps for key in fields)
    )


def platform_management_child(run: Any, parent: Any, read=None) -> bool:
    from app.application.admin_control.duty_dispatch import reserved_employee_child
    from app.application.super_employee.engineering_action import matches_reserved_engineering_child

    return (
        matches_reserved_engineering_child(run, parent) or reserved_employee_child(run, parent)
        or _architect_dependencies(run, parent, read)
    )


def _parent(run: Any, read_run: Callable[[str], Any]) -> Any:
    context = run.metadata.get("runtime_context") or {}
    parent = read_run(str(context.get("parent_run_id") or ""))
    if (
        parent is None
        or parent.run_id == run.run_id
        or _scope(parent) != _scope(run)
        or not run.user_id
        or (not task_models.tenant_id_of_run(run) and not platform_management_child(run, parent, read_run))
    ):
        raise SubtaskContractError("subtask_parent_unavailable", "子任务缺少同一授权范围的原父任务")
    return parent


def _plan_input(run: Any, *, snapshot: bool = True) -> dict[str, Any]:
    meta = run.metadata
    if meta.get("runtime_type") == "xiaox":
        data = {"objective": run.message, "input": meta.get("_xiaox_input_data")}
    else:
        history = (meta.get("plan_revision") or {}).get("history") or []
        plan = (history[0].get("plan") if history else None) or meta.get("plan") or {}
        data = {
            "plan_id": plan.get("plan_id"), "nodes": plan.get("nodes") or [],
            "assignments": (plan.get("metadata") or {}).get("assignment_contracts") or {},
        }
    return copy.deepcopy(data) if snapshot else data


def _input_matches(run: Any, contract: SubtaskContract) -> bool:
    changes = xcagi_core.subtask_input_changes(_plan_input(run, snapshot=False), contract.input_data)
    if not changes:
        return changes is not None
    # Isolate the changed inputs before invoking any host receipt reader.
    changes = copy.deepcopy(changes)
    from app.application.agent_orchestrator import param_references as refs
    from app.application.agent_orchestrator.result_verification import verified_step_output
    from app.application.agent_orchestrator.tool_spec import get_tool_action_spec

    outputs = {
        step.node_id: verified_step_output(run, step)
        for step in run.steps
        if step.status == "completed"
    }
    for expected, actual_params in changes:
        tool, action = expected["tool_id"], expected["action"]
        spec = get_tool_action_spec(tool, action)
        raw, deferred = refs.host_reference_params(tool, action, expected["params"])
        errors: list[str] = []
        resolved = refs.resolve_references(raw, outputs, errors, spec.input_schema if spec else None)
        if errors or refs.apply_reference_values(resolved, deferred) != actual_params:
            return False
    return True


def _required_object(**fields: Any) -> dict[str, Any]:
    return {"type": "object", "required": list(fields), "properties": fields}


def _actions_and_output(run: Any) -> tuple[list[str] | None, dict[str, Any]]:
    from app.application.agent_orchestrator.tool_spec import get_tool_action_spec

    if run.metadata.get("runtime_type") == "xiaox":
        result = _required_object(ok={"const": True}, output={"type": "string"})
        return run.metadata.get("runtime_allowed_actions"), _required_object(xiaox_result=result)
    from app.application.agent_orchestrator.run_models import active_plan_steps

    actions = []
    properties = {}
    # Superseded nodes stay on the ledger; the output contract follows the active graph.
    for step in active_plan_steps(run):
        if step.status == "skipped":
            continue
        if (step.tool_id, step.action) == ("clarify", "ask"):
            # The host checks the owner's clarification receipt outside AgentToolExecutor.
            properties[step.node_id] = _required_object(answer_confirmed={"const": True})
            continue
        spec = get_tool_action_spec(step.tool_id, step.action)
        if spec is None:
            raise SubtaskContractError("subtask_capability_missing", "子任务工具能力未登记")
        actions.append(f"{step.tool_id}.{step.action}")
        properties[step.node_id] = copy.deepcopy(spec.output_schema)
    outputs = _required_object(**properties)
    outputs["additionalProperties"] = False
    return actions, _required_object(node_outputs=outputs)


def _delegated_recovery_reads(parent: Any, run: Any, task_id: str) -> set[str]:
    """Use the parent's original delegated read scope for an issued action."""
    from app.application.agent_orchestrator.tool_spec import get_tool_action_spec

    context = run.metadata.get("runtime_context") or {}
    goal_node_id = context.get("goal_node_id")
    if len(run.steps) != 1 or context.get("source") != "xiaox_runtime" or not goal_node_id:
        return set()
    step = run.steps[0]
    for call in _child_calls(parent):
        if (
            call.get("child_task_id") != task_id
            or call.get("goal_node_id") != goal_node_id
            or (call.get("tool_id"), call.get("action"), call.get("params"))
            != (step.tool_id, step.action, step.params)
        ):
            continue
        return {
            action
            for action in call.get("narrowed_allowed_actions") or []
            if (spec := get_tool_action_spec(*action.split(".", 1))) is not None
            and spec.read_only
            and spec.idempotent
            and spec.risk == "low"
        }
    return set()


def _parent_deadline(parent: Any) -> str | None:
    contract = parent.metadata.get(CONTRACT_KEY)
    if contract:
        return validate_contract(contract).deadline
    metadata = parent.metadata.get("xiaox_runtime") or {}
    value = metadata.get("execution_deadline_at", metadata.get("deadline_at"))
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return datetime.fromtimestamp(value, UTC).isoformat()
    return None


def recorded_budget_units(record: dict[str, Any], key: str) -> int:
    units = costs.parse_cost_units(record.get(key, 0))
    if units is None:
        raise SubtaskContractError("subtask_budget_unknown", f"原任务费用字段 {key} 尚待核对")
    return units


def _child_calls(parent: Any) -> Any:
    runtime = parent.metadata.get("xiaox_runtime") or {}
    return (runtime.get("calls") or {}).values()


@schema_check_scope()
def unaccounted_child_budget(parent: Any, read_run: Callable[[str], Any]) -> int:
    """Count unsettled child commitments once, excluding aliases debited in the parent ledger."""
    from app.application.agent_orchestrator.run_lifecycle import requires_retry_reconciliation

    def snapshot(child_id: str) -> tuple[Any, int, int | None, str]:
        child = read_run(child_id)
        if child is None or not child.metadata.get(CONTRACT_KEY):
            raise SubtaskContractError("subtask_budget_unknown", "原子任务预算缺少可核对回执")
        contract = validate_contract(child.metadata[CONTRACT_KEY])
        spent = recorded_budget_units(child.metadata, "ai_cost_units_total")
        return child, spent, contract.budget.cost_units, contract.task_id

    def bounded() -> bool:
        context = parent.metadata.get("runtime_context") or {}
        return costs.extract_ai_cost_budget_units(parent.metadata, context) is not None

    total = xcagi_core.child_commitments(
        parent, _child_calls(parent), snapshot, requires_retry_reconciliation, bounded, recorded_budget_units
    )
    if total is None:
        raise SubtaskContractError("subtask_budget_unknown", "在途子任务没有明确预算上限")
    return total


def reservation_aliases(parent: Any, task_id: str) -> list[dict[str, Any]]:
    return [row for row in _child_calls(parent) if row.get("child_task_id") == task_id]


def allocated_child_budget(parent: Any, reader: Callable[[], Callable[[str], Any]]) -> int:
    """Read a fresh child snapshot only after validating both parent counters."""
    return (
        recorded_budget_units(parent.metadata, "ai_cost_units_total")
        + recorded_budget_units(parent.metadata, "reserved_cost_units")
        + unaccounted_child_budget(parent, reader())
    )


def validate_run_contract_output(run: Any, output: Any | None = None) -> None:
    """Validate the original frozen contract against the active graph's official schema."""
    from app.domain.task_lifecycle.subtask_contract import validate_contract_output

    contract = run.metadata.get(CONTRACT_KEY)
    if not contract:
        raise SubtaskContractError("contract_missing", "原子任务缺少冻结合同")
    revised = (run.metadata.get("plan_revision") or {}).get("version")
    schema = _actions_and_output(run)[1] if revised else None
    if output is None and not revised:
        output = _assignment_contract_envelope(run, contract)
    validate_contract_output(contract, run.final_output if output is None else output, output_schema=schema)


def _assignment_contract_envelope(run: Any, contract: dict[str, Any]) -> Any:
    """Apply the contract size limit to business output, preserving both SQL audit copies."""
    final = run.final_output
    if (
        run.status != "completed" or len(run.steps) != 1
        or contract.get("delivery_kind") != "envelope" or contract.get("delivery_schema")
    ):
        return final
    step = run.steps[0]
    payload = step.params.get("input")
    if (step.tool_id, step.action) != ("employee", "execute") or not (
        isinstance(payload, dict) and isinstance(payload.get("assignments"), list)
    ):
        return final
    if contract.get("output_schema") != _actions_and_output(run)[1]:
        return final
    from app.application.agent_orchestrator.result_verification import latest_step_call

    call = latest_step_call(run, step)
    nodes = final.get("node_outputs")
    node = nodes.get(step.node_id) if isinstance(nodes, dict) else None
    if (
        call is None or not isinstance(node, dict) or set(nodes) != {step.node_id}
        or step.status != "completed" or call.status != "completed"
        or node.get("execution_receipt") != call.output
        or node.get("verification") != call.metadata.get("verification")
    ):
        return final
    # Only the two exact host copies are omitted; every actual business field
    # stays in the same bounded schema, and the ledger is never rewritten.
    return {"node_outputs": {step.node_id: {
        key: value for key, value in node.items() if key not in {"verification", "execution_receipt"}
    }}}


def _bind_first_child_goal_scope(run: Any, context: dict[str, Any]) -> None:
    """Complete host-derived identities before the initial SQL child admission."""
    goal = run.metadata.get("runtime_goal_contract")
    if goal is None:
        return
    original = run.metadata.get("runtime_context") or {}
    missing = {
        key: context[key] for key in ("parent_task_id", "root_run_id") if original.get(key) is None
    }
    if not missing:
        return
    digest = goals.validate_runtime_goal(run)
    if run.metadata.get("runtime_goal_digest") != digest:
        raise SubtaskContractError("subtask_goal_scope_changed", "原目标合同摘要不一致")
    calls = (run.tool_calls, run.llm_calls, run.retrieval_calls)
    if (
        run.events or any(calls) or run.artifacts or run.final_output
        or run.metadata.get("xiaox_runtime") or "obligations" in goal
    ):
        raise SubtaskContractError("subtask_goal_scope_changed", "已有原目标证据，不能补写子任务身份")
    updated = {key: copy.deepcopy(value) for key, value in goal.items() if key != "digest"}
    updated["scope"].update(missing)
    # The new scope may contain only the missing host identities.
    admitted = copy.copy(run)
    admitted.metadata = {**run.metadata, "runtime_context": context}
    if updated["scope"] != goals.goal_scope(admitted):
        raise SubtaskContractError("subtask_goal_scope_changed", "子任务原有授权范围不能改变")
    digest = goals.canonical_digest(updated)
    run.metadata.update(
        runtime_goal_contract={**updated, "digest": digest}, runtime_goal_digest=digest
    )


def _assignment(parent, context):
    plan = (parent.metadata.get("plan") or {}).get("metadata") or {}
    return (plan.get("assignment_contracts") or {}).get(str(context.get("node_id") or "")) or {}


def prepare_subtask_contract(
    run: Any, read_run: Callable[[str], Any], *, initial_admission: bool = False
) -> dict[str, Any] | None:
    """Pure preparation; no parent mutation, budget debit, worker or file creation."""
    context = run.metadata.get("runtime_context") or {}
    if not context.get("parent_run_id"):
        if run.metadata.get(CONTRACT_KEY):
            raise SubtaskContractError("subtask_parent_missing", "合同必须绑定原父任务")
        return None
    parent = _parent(run, read_run)
    if run.metadata.get(CONTRACT_KEY):
        validate_subtask_binding(run, parent)
        return cast("dict[str, Any]", run.metadata[CONTRACT_KEY])
    parent_task = task_context.task_context_of(parent)
    parent_id = parent_task["task_id"]
    if (declared := context.get("parent_task_id")) and str(declared) != parent_id:
        raise SubtaskContractError("subtask_parent_changed", "子任务声明的父任务身份不一致")
    root = str(parent_task.get("root_run_id") or parent.run_id)
    if context.get("root_run_id") and str(context["root_run_id"]) != root:
        raise SubtaskContractError("subtask_root_changed", "子任务根身份与原父任务不一致")
    plan_meta = (run.metadata.get("plan") or {}).get("metadata") or {}
    handoff = bool(plan_meta.get("handoff_request")) and run.plan_id == f"handoff-{parent_id}"
    task = task_context.task_context_of(run)
    task_id = str(context.get("task_id") or task.get("task_id") or run.run_id)
    assignment = _assignment(parent, context)
    relation = "handoff" if handoff else "subtask"
    if assignment:
        identity = assignment.get("employee_id"), assignment.get("objective")
        if identity != (context.get("employee_id"), run.message):
            raise SubtaskContractError("subtask_assignment_changed", "员工执行与冻结派工提案不一致")
        task_id = assignment["task_id"]
    if not handoff and task_id == parent_id:
        if not assignment and task["attempt"] > parent_task["attempt"]:
            relation = "continuation"
            if not xcagi_core.subtask_next_attempt(task, parent_task, parent, True):
                raise SubtaskContractError("subtask_continuation_invalid", "续办必须接续原任务已停止的准确下一次尝试")
        else:
            task_id = "task_" + goals.canonical_digest([parent.run_id, run.run_id])[:40]
    context = copy.deepcopy(context)
    context.update(task_id=task_id, parent_task_id=parent_id, root_run_id=root)
    if initial_admission:
        _bind_first_child_goal_scope(run, context)
    run.metadata["runtime_context"] = context
    task_context.apply_task_context(run, context)
    from app.application.agent_orchestrator.tool_spec import build_tool_specs_v2

    granted, output_schema = _actions_and_output(run)
    if assignment and run.metadata.get("runtime_type") == "xiaox" and (
        not isinstance(granted, list) or run.metadata.get("runtime_employee_catalogue_bound") is False
    ):
        raise SubtaskContractError("subtask_capabilities_unbound", "派工必须具有所选员工当前已核定的工具范围")
    required = assignment.get("required_capabilities") or []
    scope = None
    if isinstance(required, list) and all(isinstance(item, str) for item in required):
        scope = xcagi_core.subtask_actions(
            [f"{tool}.{action}" for tool, action in build_tool_specs_v2()],
            required,
            [] if assignment else list(_delegated_recovery_reads(parent, run, task_id)),
            None if granted is None else list(granted),
        )
    if scope is None:
        raise SubtaskContractError("subtask_capability_missing", "所选员工当前工具范围不满足任务所需能力")
    actions, required, forbidden = scope
    payload = _plan_input(run)
    budget = costs.extract_ai_cost_budget_units(run.metadata, context)
    parent_budget = costs.extract_ai_cost_budget_units(
        parent.metadata, parent.metadata.get("runtime_context")
    )
    if parent_budget is not None:
        def allocated() -> int | None:
            if reservation_aliases(parent, task_id):
                return None
            return allocated_child_budget(parent, lambda: read_run)

        budget = xcagi_core.subtask_limit(parent_budget, allocated, budget)
        if budget is None:
            raise SubtaskContractError("subtask_budget_exceeded", "子任务预算不能超过父任务")
        costs.apply_ai_budget_metadata(run, {"ai_cost_budget_units": budget})
        context["ai_cost_budget_units"] = budget
    goal_digest = parent_goal_digest(parent)
    frozen = freeze_contract(
        {
            "relation": relation,
            "task_id": task_id,
            "run_id": run.run_id,
            "parent_task_id": parent_id,
            "parent_run_id": parent.run_id,
            "root_run_id": root,
            "owner_id": run.user_id,
            "tenant_id": task_models.tenant_id_of_run(run),
            "mod_id": task_models.mod_id_of_run(run),
            "employee_id": str(context.get("employee_id") or ""),
            "objective": run.message,
            "parent_goal_digest": goal_digest,
            "acceptance_conditions": assignment.get("acceptance_conditions")
            or ["输出符合冻结 Schema", "原始业务或模型回执通过现有独立核验"],
            "in_scope": assignment.get("in_scope")
            or ["在原父目标及当前身份、工作区与冻结工具授权范围内完成本任务"],
            "out_of_scope": assignment.get("out_of_scope")
            or ["父任务未授权的目标、账号、租户、Mod、工具及工作区"],
            "input_data": payload,
            "input_schema": {"type": "object"},
            "input_sources": [
                {"kind": "parent_goal", "ref": parent.run_id, "digest": goal_digest},
                {"kind": "host_context", "ref": run.run_id, "digest": goals.canonical_digest(payload)},
            ],
            "output_schema": output_schema,
            "delivery_schema": copy.deepcopy(assignment.get("output_schema") or {}),
            "delivery_kind": xcagi_core.subtask_delivery_kind(run, assignment.get("output_schema")),
            "dependency_task_ids": assignment.get("dependency_task_ids") or [],
            "required_capabilities": required,
            "allowed_actions": actions,
            "forbidden_actions": forbidden,
            "workspace": _workspace(run),
            "budget": {"cost_units": budget},
            "deadline": _parent_deadline(parent),
        }
    )
    run.metadata[CONTRACT_KEY] = frozen
    run.add_event(
        "task.contract_frozen",
        "子任务执行合同已校验并冻结",
        {
            "task_id": task_id,
            "parent_run_id": parent.run_id,
            "contract_digest": frozen["digest"],
            "revision": frozen["revision"],
        },
    )
    return frozen


def validate_subtask_binding(
    run: Any, parent: Any, *, current_goal: bool = True
) -> SubtaskContract:
    contract = validate_contract(run.metadata.get(CONTRACT_KEY))
    refusal = xcagi_core.subtask_binding(
        run, parent, contract, current_goal,
        (task_context.task_context_of, _scope, _workspace, parent_goal_digest),
        (_input_matches, _assignment, validate_contract_input),
    )
    if refusal:
        raise SubtaskContractError(*refusal)
    return contract


def check_subtask_execution(
    run: Any,
    read_run: Callable[[str], Any],
    *,
    action: str = "",
    read_control: Callable[[str], Any] | None = None,
    admitting: bool = False,
    check_uncontracted_control: bool = False,
) -> None:
    """Recheck every frozen ancestor and, for root or legacy writes, the durable run control."""
    context = run.metadata.get("runtime_context") or {}
    contracted = bool(context.get("parent_run_id") and CONTRACT_KEY in (run.metadata or {}))
    if not contracted and not check_uncontracted_control:
        return
    if read_control is None:
        read_control = getattr(getattr(read_run, "__self__", None), "latest_task_control", None)

    def binding(current):
        if contracted and (current.metadata.get("runtime_context") or {}).get("parent_run_id"):
            parent = _parent(current, read_run)
            return parent, validate_subtask_binding(current, parent)
        return None

    def stopped(identity):
        return read_control is not None and task_models.control_stops_execution(read_control(identity))

    def expired(contract):
        return contract.deadline and datetime.now(UTC) >= datetime.fromisoformat(contract.deadline)

    refusal = xcagi_core.subtask_execution(
        run, action, admitting, stopped, binding, expired, costs.extract_ai_cost_budget_units
    )
    if refusal:
        raise SubtaskContractError(*refusal)


def native_child_result_verified(child: Any, read_run: Callable[[str], Any]) -> bool:
    """Re-read native child evidence through the original receipt and goal verifier."""
    from types import SimpleNamespace

    from app.application.agent_runtime.goal_verification_task import (
        verified_goal_checkpoint,
        verify_artifact_bytes,
    )
    from app.domain.task_lifecycle import agent_runtime_results as results
    from app.infrastructure.xiaox.binding import XiaoxBinding, XiaoxBindingStore
    from app.infrastructure.xiaox.receipts import read_call_receipt

    goals.validate_runtime_goal(child)
    binding = XiaoxBinding(child)
    if results.model_unsettled(binding.metadata):
        return False
    reader = SimpleNamespace(
        repository=SimpleNamespace(get=read_run), _validate_goal=XiaoxBindingStore._validate_goal
    )
    rows = []
    for call_id, call in (binding.metadata.get("calls") or {}).items():
        if read_run(str(call.get("child_run_id") or "")) is None:
            return False
        receipt = read_call_receipt(cast("XiaoxBindingStore", reader), binding, call)
        row = copy.deepcopy(call)
        row.update(call_id=call_id, receipt=receipt, state=receipt.get("status"))
        rows.append(row)
    result = child.final_output.get("xiaox_result") or {}
    output = str(result.get("goal_response", result.get("output")) or "")
    goal = child.metadata["runtime_goal_contract"]
    answers = goals.goal_answers(child)
    snapshot = goals.goal_evidence_snapshot(goal, rows, output, answers)
    report = child.metadata.get("runtime_goal_verification") or {}
    if report.get("status") == "verified" and not verified_goal_checkpoint(
        child, binding.metadata, report, output
    ):
        return False
    verify_artifact_bytes(rows)
    return (
        not snapshot["conflicts"]
        and results.hierarchy_report_verified(child.metadata, rows, report)
        and goals.goal_report_coverage(goal, rows, output, answers, report).get("completed") is True
    )


def saved_employee_call(parent, step_id):
    from app.application.agent_orchestrator.result_verification import latest_step_call

    step = next((item for item in parent.steps if item.step_id == step_id), None)
    return step, latest_step_call(parent, step) if step is not None else None


def verify_native_employee_completion(
    run: Any, step: Any, call: Any, output: dict[str, Any], context: dict[str, Any]
) -> dict[str, Any] | None:
    """Read a delegated native employee from the host's original SQL step binding."""
    import json

    from app.application.agent_orchestrator.run_audit_scope import project_child_results
    from app.application.agent_orchestrator.run_repository import get_agent_run_repository
    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
    from app.application.agent_orchestrator.verification_readback import _report, _scope_matches
    from app.application.agent_runtime.gateway import public_runtime_result
    from app.domain.task_lifecycle import results

    if (step.tool_id, step.action) != ("employee", "execute"):
        return None
    source = "native_employee_run"
    repository = get_agent_run_repository()
    if not isinstance(repository, SQLAlchemyAgentRunRepository):
        return _report("inconclusive", "employee_original_run_unavailable", source)
    parent = repository.get(run.run_id)
    if parent is None or not _scope_matches(parent, step, call, context):
        return _report("failed", "employee_native_scope_changed", source)
    original, saved_call = saved_employee_call(parent, step.step_id)
    if saved_call is None or not xcagi_core.employee_call_matches(
        original, saved_call, step, call, output, goals.canonical_digest
    ):
        return _report("failed", "employee_native_call_changed", source)
    employee = str(step.params.get("employee_id") or step.params.get("pack_id") or "")
    children = (repository.get(key) for key in parent.metadata.get("child_results") or {})
    binding, error = xcagi_core.native_employee_child(
        children, parent, step, context, employee, validate_subtask_binding
    )
    if binding is None:
        return _report("failed", error, source) if error else None
    child, contract = binding
    originals = project_child_results(parent, repository.get, require_verified_completion=True)
    proof = originals.get(child.run_id)
    if proof is None:
        return _report("inconclusive", "employee_native_unverified", source)
    verdict, expected = xcagi_core.native_employee_receipt(
        output, child, proof, results.StepOutputs, public_runtime_result
    )
    if verdict == "changed":
        return _report("failed", "employee_native_receipt_changed", source)
    if verdict == "unverified":
        return _report("inconclusive", "employee_native_unverified", source)
    from app.application.super_employee.engineering_candidate import architect_usage

    state = proof.get("status")
    completed = expected is not None
    if expected is not None:
        delivery = {
            "employee_id": employee,
            "agent_run_id": child.run_id,
            "task_id": contract.task_id,
            "business_success": True,
            "status": state,
            "output": expected.get("output", ""),
        }
        if contract.delivery_kind == "json_text":
            delivery["delivery"] = json.loads(expected["output"])
    return _report(
        "verified",
        "result_verified",
        source,
        scope="business_effect" if completed else "task_admission",
        admission_verified=True,
        business_effect_verified=completed,
        task_id=child.run_id,
        assignment_task_id=step.node_id,
        contract_digest=contract.digest,
        current_child_status=state,
        **({"architect_usage": architect_usage(child)} if completed and employee == "top-architect" else {}),
        **({"verified_delivery": delivery} if completed else {}),
    )
