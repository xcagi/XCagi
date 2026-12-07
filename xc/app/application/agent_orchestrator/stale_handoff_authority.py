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


def _registered_handoff_child(parent: AgentRun, child: AgentRun) -> bool:
    from app.application.agent_orchestrator.run_audit_scope import contracted_child_identity

    links = parent.metadata.get("child_results")
    receipt = links.get(child.run_id) if isinstance(links, dict) else None
    runtime = child.metadata.get("runtime_context")
    origin = parent.metadata["runtime_context"]
    if not isinstance(receipt, dict) or not isinstance(runtime, dict):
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


def _handoff_recovery_grant(db: Any, child: AgentRun) -> bool | None:
    """True permits queue admission, False denies it, None defers this row for a later check."""
    from sqlalchemy.exc import TimeoutError as PoolTimeout

    from app.application.agent_orchestrator.tool_permission import actor_tool_denial
    from app.application.employee_runtime.handoff_commit import is_handoff_bridge
    from app.db import HostSessionLocal
    from app.db.models.agent import AgentRunRecord
    from app.infrastructure.auth.agent_mod_scope import AgentModAuthorizationError, _bound_actor

    context = child.metadata.get("runtime_context") or {}
    parent_id = str(context.get("parent_run_id") or "")
    if not parent_id.startswith("handoff_parent_"):
        return True
    record = db.get(AgentRunRecord, parent_id)
    if record is None:
        return False
    parent = agent_run_from_dict(_load_payload(record.payload_json))
    if (
        parent.run_id != parent_id
        or not is_handoff_bridge(parent)
        or not _registered_handoff_child(parent, child)
    ):
        return False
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


def _registered_handoff_bridge(db: Any, parent: AgentRun) -> bool:
    from app.application.employee_runtime.handoff_commit import is_handoff_bridge
    from app.db.models.agent import AgentRunRecord

    if not is_handoff_bridge(parent):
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
        if child.run_id == child_id and _registered_handoff_child(parent, child):
            return True
    return False
