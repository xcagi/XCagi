"""Verify the original durable parent, child and bridge of a stale handoff."""
from __future__ import annotations

import json
from typing import Any

from app.application.agent_orchestrator.run_models import AgentRun, agent_run_from_dict
from app.utils.operational_errors import RECOVERABLE_ERRORS


def _load_payload(raw: str) -> dict[str, Any]:
    try:
        data = json.loads(raw or "{}")
    except RECOVERABLE_ERRORS:
        return {}
    return data if isinstance(data, dict) else {}


def _declares_handoff(metadata: dict) -> bool:
    from app.application.agent_orchestrator.subtask_contracts import CONTRACT_KEY

    contract = metadata.get(CONTRACT_KEY)
    return isinstance(contract, dict) and contract.get("relation") == "handoff"


def _registered_handoff_child(parent: AgentRun, child: AgentRun) -> bool:
    from app.application.agent_orchestrator.run_audit_scope import contracted_child_identity

    links = parent.metadata.get("child_results")
    receipt = links.get(child.run_id) if isinstance(links, dict) else None
    runtime = child.metadata.get("runtime_context")
    origin = parent.metadata.get("runtime_context")
    if not isinstance(receipt, dict) or not isinstance(runtime, dict) or not isinstance(origin, dict):
        return False
    try:
        contract = contracted_child_identity(parent, child)
    except (AttributeError, KeyError, TypeError, ValueError):
        return False
    return (
        contract.relation == "handoff"
        and all(
            receipt.get(key) == value
            for key, value in (
                ("contract_digest", contract.digest),
                ("parent_run_id", parent.run_id),
                ("parent_task_id", contract.parent_task_id),
                ("task_id", contract.task_id),
                ("employee_id", contract.employee_id),
                ("user_id", contract.owner_id),
                ("tenant_id", contract.tenant_id),
                ("mod_id", contract.mod_id),
            )
        )
        and all(
            runtime.get(key) == origin.get(key)
            for key in (
                "_actor_authorization",
                "_mod_authorization",
                "_credential_authorization",
                "workspace_id",
                "workspace_path",
            )
        )
    )


def _matches_recovery_parent(
    parent: AgentRun, child: AgentRun, task_id: str, scope: tuple[str, str, str]
) -> bool:
    from app.application.agent_orchestrator.run_audit_scope import _result_scope
    from app.application.agent_orchestrator.task_context import task_context_of
    from app.application.employee_runtime.handoff_commit import is_handoff_bridge

    context = child.metadata.get("runtime_context") or {}
    original = parent.metadata.get("runtime_context") or {}
    receipt = (parent.metadata.get("child_results") or {}).get(child.run_id)
    # 合同冻结会为子任务补写 root_run_id；根父任务的原始上下文没有该字段，
    # 因此按父任务自身的根身份归一比较，仍拒绝指向其他根的伪造值。
    expected_root = str(original.get("root_run_id") or parent.run_id)
    child_root = str(context.get("root_run_id") or "")
    if (
        scope != _result_scope(parent)
        or task_context_of(parent).get("task_id") != task_id
        or not isinstance(receipt, dict)
        or not context.get("employee_id")
        or child_root not in {"", expected_root}
        or any(
            receipt.get(key) != value
            for key, value in {
                "parent_run_id": parent.run_id,
                "parent_task_id": task_id,
                "tenant_id": scope[1],
                "user_id": scope[0],
                "mod_id": scope[2],
                "employee_id": context.get("employee_id"),
            }.items()
        )
        or any(
            context.get(key) != original.get(key)
            for key in (
                "_actor_authorization",
                "_mod_authorization",
                "_credential_authorization",
                "workspace_id",
                "workspace_path",
                "user_id",
            )
        )
    ):
        return False
    if (is_handoff_bridge(parent) or _declares_handoff(child.metadata)) and not (
        _registered_handoff_child(parent, child)
    ):
        return False
    return True


def _handoff_recovery_grant(db: Any, child: AgentRun) -> bool | None:
    """True permits queue admission, False denies it, None defers this row for a later check."""
    from app.application.employee_runtime.handoff_commit import is_handoff_bridge
    from app.db.models.agent import AgentRunRecord

    context = child.metadata.get("runtime_context") or {}
    parent_id = str(context.get("parent_run_id") or "")
    bridge = parent_id.startswith("handoff_parent_")
    if not bridge and not _declares_handoff(child.metadata):
        return True
    record = db.get(AgentRunRecord, parent_id)
    if record is None:
        return False
    parent = agent_run_from_dict(_load_payload(record.payload_json))
    if (
        parent.run_id != parent_id
        or (bridge and not is_handoff_bridge(parent))
        or not _registered_handoff_child(parent, child)
    ):
        return False
    return _handoff_actor_grant(child)


def _handoff_actor_grant(child: AgentRun) -> bool | None:
    from sqlalchemy.exc import TimeoutError as PoolTimeout

    from app.application.agent_orchestrator.tool_permission import actor_tool_denial
    from app.db import HostSessionLocal
    from app.infrastructure.auth.agent_mod_scope import AgentModAuthorizationError, _bound_actor

    context = child.metadata.get("runtime_context") or {}
    try:
        with HostSessionLocal() as host:
            actor = _bound_actor(context, session=host)
            for step in child.steps:
                denial = actor_tool_denial(
                    step.tool_id, step.action, context, step.params, resolved_actor=actor
                )
                if denial is not None:
                    return None if denial.get("reason") == "permission_check_failed" else False
    except AgentModAuthorizationError:
        return False
    except RECOVERABLE_ERRORS + (PoolTimeout,):
        return None
    return True


def _registered_handoff_anchor(db: Any, parent: AgentRun) -> bool:
    from app.application.employee_runtime.handoff_commit import is_handoff_bridge
    from app.db.models.agent import AgentRunRecord

    bridge = is_handoff_bridge(parent)
    if not bridge and (parent.steps or parent.tool_calls or parent.metadata.get("plan")):
        return False
    linked = parent.metadata.get("child_results")
    if not isinstance(linked, dict):
        return False
    for child_id in linked:
        record = db.get(AgentRunRecord, child_id)
        if record is None or record.user_id != parent.user_id:
            continue
        try:
            child = agent_run_from_dict(_load_payload(record.payload_json))
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        # An ordinary no-plan parent only anchors work while its registered
        # delegated child is live. Its own executable steps remain independent.
        if not bridge and child.status not in {"planning", "running", "retrying", "queued", "waiting_user"}:
            continue
        if child.run_id == child_id and _registered_handoff_child(parent, child):
            return True
    return False


def _handoff_retry_witness(record: Any, execution: Any) -> str:
    from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest as canonical_hash

    lease = (
        None
        if execution is None
        else (
            execution.state,
            execution.execution_count,
            execution.lease_owner,
            execution.lease_expires_at,
            execution.updated_at,
        )
    )
    return canonical_hash((record.status, record.updated_at, record.payload_json, lease))


def _startup_handoff_witness(db: Any, record: Any) -> str | None:
    """Identify an original bridge or registered explicit handoff during rediscovery."""
    from app.db.models.agent import AgentRunRecord

    metadata = _load_payload(record.payload_json).get("metadata") or {}
    context = metadata.get("runtime_context") if isinstance(metadata, dict) else None
    if not isinstance(context, dict):
        return None
    parent_id = context.get("parent_run_id")
    if not isinstance(parent_id, str) or not parent_id:
        return None
    if not parent_id.startswith("handoff_parent_"):
        if not _declares_handoff(metadata):
            return None
        parent = db.get(AgentRunRecord, parent_id)
        if parent is None:
            return None
        try:
            child_run = agent_run_from_dict(_load_payload(record.payload_json))
            parent_run = agent_run_from_dict(_load_payload(parent.payload_json))
            if not _registered_handoff_child(parent_run, child_run):
                return None
        except (AttributeError, KeyError, TypeError, ValueError):
            return None
    return _handoff_retry_witness(record, None)
