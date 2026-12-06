"""05: startup and expired worker leases use the same replay-safety fence."""

from __future__ import annotations

import copy
from dataclasses import replace

import pytest

from app.application.agent_orchestrator import tool_spec
from app.application.agent_orchestrator.run_lifecycle import safe_continuation_error
from app.application.agent_orchestrator.run_models import AgentRun, AgentStep, ToolCall
from app.application.agent_orchestrator.task_background import BackgroundTaskExecutionMixin
from app.application.workflow.workflow_types import PlanGraph, WorkflowNode, plan_to_dict


@pytest.mark.parametrize(
    ("registry_override", "allowed"),
    [
        ({}, True),
        ({"read_only": False}, False),
        ({"risk": "medium"}, False),
        ({"idempotent": False}, False),
    ],
    ids=["safe-read", "write", "risk-raised", "idempotency-revoked"],
)
def test_original_run_replay_policy_matches_startup_and_takeover(
    monkeypatch, registry_override, allowed
):
    spec = tool_spec.get_tool_action_spec("business_db", "read")
    assert spec is not None and spec.read_only and spec.idempotent and spec.risk == "low"
    current = replace(spec, **registry_override)
    original_lookup = tool_spec.get_tool_action_spec
    monkeypatch.setattr(
        tool_spec,
        "get_tool_action_spec",
        lambda tool, action: (
            current if (tool, action) == ("business_db", "read") else original_lookup(tool, action)
        ),
    )
    step = AgentStep(
        node_id="query",
        tool_id="business_db",
        action="read",
        params={"entity": "customers"},
        risk="low",
        idempotent=True,
        status="running",
        attempt_count=1,
    )
    run = AgentRun(
        user_id="1",
        message="original query",
        status="running",
        plan_id="original-plan",
        steps=[step],
    )
    run.metadata["task_context"] = {"task_id": "original-task", "attempt": 1}
    run.metadata["plan"] = plan_to_dict(
        PlanGraph(
            plan_id=run.plan_id,
            intent="customers_query",
            nodes=[
                WorkflowNode(
                    node_id=step.node_id,
                    tool_id=step.tool_id,
                    action=step.action,
                    params=step.params,
                    risk=step.risk,
                    idempotent=step.idempotent,
                )
            ],
        )
    )
    call = ToolCall(
        step_id=step.step_id, node_id=step.node_id, tool_id=step.tool_id, action=step.action
    )
    run.tool_calls.append(call)
    original = copy.deepcopy(run)
    assert (not safe_continuation_error(run)) is allowed
    assert BackgroundTaskExecutionMixin()._prepare_expired_execution_recovery(run) is allowed
    assert run.run_id == original.run_id
    assert run.metadata["task_context"] == original.metadata["task_context"]
    assert run.metadata["plan"] == original.metadata["plan"]
    assert step.step_id == original.steps[0].step_id
    assert step.idempotent == original.steps[0].idempotent
    assert step.attempt_count == original.steps[0].attempt_count
    assert call.call_id == original.tool_calls[0].call_id
    if allowed:
        assert run.status == "queued"
        assert step.status == "pending"
        assert call.status == "failed"
        assert call.error == "worker_lease_expired"
    else:
        assert run.status == "blocked"
        assert run.metadata["non_retryable"] is True
        assert run.metadata["recovery"]["state"] == "manual_reconciliation_required"
        assert call.status == "running"
