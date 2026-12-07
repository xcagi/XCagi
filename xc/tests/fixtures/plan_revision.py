"""Persisted plan revision scenarios shared by SQL, migration and recovery tests."""

import copy

from app.application.agent_orchestrator.plan_revision import PlanRevision, goal_digest
from app.application.agent_orchestrator.redecomposition import reserve_redecomposition_attempt
from app.application.agent_orchestrator.run_models import AgentRun, AgentStep, ToolCall
from app.application.workflow.workflow_types import PlanGraph, WorkflowNode, plan_to_dict
from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest


def _failed_run(
    repo,
    *,
    parent=None,
    new_ids=("replacement",),
    no_effect=False,
    user_id="owner",
    tenant_id="tenant",
    downstream_value="{{broken.value}}",
    output_schema=None,
    native=False,
):
    run = AgentRun(user_id, "retrieve the original business facts", status="failed")
    run.metadata["task_context"] = {"task_id": run.run_id}
    run.metadata["runtime_context"] = {"tenant_id": str(tenant_id), "max_cost_units": 100}
    if parent:
        run.metadata["runtime_context"]["parent_run_id"] = parent.run_id
    run.metadata["ai_cost_units_total"] = 7
    run.steps = [
        AgentStep(
            "broken", "customers", "query", idempotent=True, status="failed", error="unavailable"
        ),
        AgentStep(
            "downstream",
            "customers",
            "query",
            idempotent=True,
            params={"value": downstream_value},
            depends_on=["broken"],
        ),
        AgentStep(
            "independent",
            "customers",
            "query",
            idempotent=True,
            status="completed",
            output={"value": "preserved"},
        ),
    ]
    if native:
        run.steps = run.steps[:1]
    graph = PlanGraph(
        plan_id="original-plan",
        intent="query",
        nodes=[
            WorkflowNode(
                step.node_id,
                step.tool_id,
                step.action,
                idempotent=step.idempotent,
                params=copy.deepcopy(step.params),
                depends_on=list(step.depends_on),
            )
            for step in run.steps
        ],
    )
    run.plan_id, run.intent = graph.plan_id, graph.intent
    run.metadata["plan"] = plan_to_dict(graph)
    run.tool_calls = [
        ToolCall(
            step_id=run.steps[0].step_id,
            node_id="broken",
            tool_id="customers",
            action="query",
            status="failed",
            output={
                "success": False,
                "error_code": "capability_unavailable",
                **(
                    {"execution": {"outcome": "not_executed", "committed": False}}
                    if no_effect
                    else {}
                ),
            },
        )
    ]
    from app.application.agent_orchestrator.result_verification import (
        bind_execution_receipt,
        freeze_verification_contract,
    )
    from app.application.agent_orchestrator.tool_spec import get_tool_action_spec

    freeze_verification_contract(
        run,
        run.steps[0],
        run.tool_calls[0],
        get_tool_action_spec("customers", "query"),
        run.metadata["runtime_context"],
    )
    bind_execution_receipt(run.tool_calls[0])
    original = repo.save(run)
    if parent:
        action = {}
        if native:
            step = original.steps[0]
            action = {"tool_id": step.tool_id, "action": step.action, "params": step.params}
            action["fingerprint"] = canonical_digest(action)
        parent.metadata["runtime_type"] = "xiaox"
        parent.metadata["xiaox_runtime"] = {
            "version": 1,
            "calls": {
                "original-call": {
                    **action,
                    "child_run_id": original.run_id,
                    "child_task_id": original.metadata["task_context"]["task_id"],
                    "state": "failed",
                    "reservation_units": 0,
                    "reservation_state": "released",
                }
            },
        }
        repo.save(parent)
    reserved = copy.deepcopy(original)
    for new_id in new_ids:
        reserve_redecomposition_attempt(
            reserved,
            attempt_id=f"attempt-{new_id}",
            expected_version=0,
            proposal=_proposal(original, new_id=new_id, output_schema=output_schema).model_dump(
                mode="json"
            ),
        )
    assert repo.save_if_unchanged(reserved, original)
    return repo.get(original.run_id)


def _proposal(run, *, new_id="replacement", output_schema=None):
    contract = {
        "goal_refs": ["broken"],
        "acceptance": ["independently verify the original facts"],
        "output_schema": output_schema
        if output_schema is not None
        else {
            "type": "object",
            "properties": {"value": {"type": "string"}},
            "required": ["value"],
        },
    }
    customer_query = {"tool_id": "customers", "action": "query", "idempotent": True, "risk": "low"}
    return PlanRevision.model_validate(
        {
            "base_version": (run.metadata.get("plan_revision") or {}).get("version", 0),
            "goal_digest": goal_digest(run),
            "reason": "original capability is unavailable; use another read",
            "replacements": {"broken": [f"{new_id}_lookup", new_id]},
            "output_sources": {"broken": new_id},
            "nodes": [
                {
                    "node_id": f"{new_id}_lookup",
                    **customer_query,
                    "params": {"keyword": "alternative"},
                },
                {
                    "node_id": new_id,
                    **customer_query,
                    "depends_on": [f"{new_id}_lookup"],
                },
            ],
            "contracts": {new_id: contract, f"{new_id}_lookup": contract},
        }
    )
