"""Exercise the browser continuation contract with real sessions, grants and queue records."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.application.agent_orchestrator import AgentOrchestrator
from app.application.agent_orchestrator.approval_grant import issue_approval_grant
from app.application.agent_orchestrator.run_models import AgentRun, AgentStep
from app.application.agent_orchestrator.run_repository import InMemoryAgentRunRepository
from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
from app.application.agent_orchestrator.task_execution_repository import (
    InMemoryTaskExecutionRepository,
)
from app.application.agent_orchestrator.task_execution_sql_repository import (
    SQLAlchemyTaskExecutionRepository,
)
from app.db.models import Tenant
from app.db.models.agent_approval import AgentApprovalConsumption
from app.fastapi_routes.domains.agent import agent_routes, route_support
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


@pytest.fixture(params=["sql", "memory"])
def continuation(request, monkeypatch, trusted_actor):
    owner = trusted_actor(user_id=31, tenant_id=8)
    with owner.factory.begin() as db:
        db.add(Tenant(id=8, code="auto-continuation", owner_user_id=31, is_active=True))
    if request.param == "sql":
        runs = SQLAlchemyAgentRunRepository(session_factory=owner.factory)
        queue = SQLAlchemyTaskExecutionRepository(session_factory=owner.factory)
    else:
        runs = InMemoryAgentRunRepository()
        queue = InMemoryTaskExecutionRepository(run_repository=runs)
    for module in (agent_routes, route_support):
        monkeypatch.setattr(module, "get_agent_run_repository", lambda: runs)
        monkeypatch.setattr(module, "get_task_execution_repository", lambda: queue)
    monkeypatch.setattr(
        agent_routes, "AgentOrchestrator", lambda: AgentOrchestrator(repository=runs)
    )
    monkeypatch.setattr(agent_routes, "notify_agent_task_dispatcher", lambda: None)
    app = FastAPI()
    app.include_router(agent_routes.router)
    with TestClient(app) as client:
        yield owner, runs, queue, client


def _waiting(owner, runs, *, risk="low", mode="full", reason="", tool="employee", action="list"):
    step = AgentStep(
        node_id="node",
        tool_id=tool,
        action=action,
        status="waiting_user",
        risk=risk,
        idempotent=risk == "low",
    )
    run = AgentRun(
        user_id=str(owner.user_id),
        message="check",
        status="waiting_user",
        steps=[step],
        metadata={"runtime_context": {**owner.context, "chat_approval_mode": mode}},
    )
    run.add_event(
        "step.waiting_user",
        "wait",
        {
            "step_id": step.step_id,
            "idempotent": step.idempotent,
            **({"reason": reason} if reason else {}),
        },
    )
    runs.save(run)
    return run, issue_approval_grant(run, principal_id=run.user_id)["grant"]


def _post(client, owner, run, grant, source="chat_approval_full_auto"):
    return client.post(
        f"/api/agent/runs/{run.run_id}/continue",
        headers=owner.headers,
        json={"approval_grant": grant, "runtime_context": {"source": source}},
    )


def test_automatic_continuation_records_queue_request_without_human_approval(continuation):
    owner, runs, queue, client = continuation
    run, grant = _waiting(owner, runs)
    wait_event = next(e for e in reversed(run.events) if e.event_type == "step.waiting_user")
    response = _post(client, owner, run, grant)
    assert response.status_code == 202, response.text
    saved = runs.get(run.run_id)
    assert saved.status == "queued" and queue.get(run.run_id).state == "queued"
    assert (
        saved.metadata["dispatch"]["automatic_continuation"]["waiting_event_id"]
        == wait_event.event_id
    )
    assert "approved_step_id" not in saved.metadata["dispatch"]
    assert "approval_receipt" not in saved.metadata
    assert "step.approved" not in {e.event_type for e in saved.events}
    assert (
        next(e for e in saved.events if e.event_type == "task.queued").data["requested_by"]
        == run.user_id
    )
    with owner.factory() as db:
        assert db.query(AgentApprovalConsumption).filter_by(run_id=run.run_id).count() == 1
    assert _post(client, owner, run, grant).status_code != 202


@pytest.mark.parametrize(
    "case",
    [
        "member",
        "different_session",
        "manual_mode",
        "high",
        "unknown",
        "requires_decision",
        "superseded_event",
    ],
)
def test_waiting_rejection_preserves_grant_for_explicit_confirmation(
    continuation, trusted_actor, case
):
    owner, runs, queue, client = continuation
    caller = owner
    options = {}
    if case == "member":
        with owner.factory.begin() as db:
            db.get(Tenant, 8).owner_user_id = None
    elif case == "different_session":
        caller = trusted_actor(user_id=31, tenant_id=8)
    elif case == "manual_mode":
        options["mode"] = "manual"
    elif case == "high":
        options["risk"] = "high"
    elif case == "unknown":
        options["action"] = "unregistered"
    elif case == "requires_decision":
        options["reason"] = "requires_user_decision"
    run, grant = _waiting(owner, runs, **options)
    if case == "superseded_event":
        run.add_event(
            "step.waiting_user",
            "new decision",
            {"step_id": run.steps[0].step_id, "idempotent": True},
        )
        runs.save(run)
    response = _post(client, caller, run, grant)
    assert response.status_code == (403 if case == "superseded_event" else 409), response.text
    assert runs.get(run.run_id).status == "waiting_user" and queue.get(run.run_id) is None
    with owner.factory() as db:
        assert db.query(AgentApprovalConsumption).filter_by(run_id=run.run_id).count() == 0
    current_grant = issue_approval_grant(run, principal_id=run.user_id)["grant"]
    response = _post(client, owner, run, current_grant, source="chat_approval_card")
    assert response.status_code == 202, response.text
    assert runs.get(run.run_id).metadata["approval_receipt"]["approved_by"] == run.user_id
