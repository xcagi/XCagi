from io import BytesIO

import pytest
from openpyxl import load_workbook

from app.application.agent_orchestrator import AgentOrchestrator
from app.application.agent_orchestrator.approval_grant import ApprovalGrantError
from app.application.agent_orchestrator.artifact_files import read_verified_run_file
from app.application.agent_orchestrator.owner_preauthorization import confirmed_plan, draft_plan
from app.application.agent_orchestrator.run_repository import InMemoryAgentRunRepository
from app.db.models.tenant import Tenant
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


@pytest.fixture
def business_owner(trusted_actor, monkeypatch, tmp_path):
    from app.application.agent_orchestrator import artifact_files
    from app.application.tools import workflow_spreadsheet_scope as scope

    actor = trusted_actor(user_id=21, tenant_id=9, permissions=["tool.excel_analysis.export"])
    # Production exposes a zero-argument factory function, not a sessionmaker.
    from app import db as host_db

    monkeypatch.setattr(host_db, "HostSessionLocal", lambda: actor.factory())
    with actor.factory.begin() as db:
        db.add(Tenant(id=actor.tenant_id, code="owner-plan", owner_user_id=actor.user_id))
    actor.context["conversation_id"] = actor.context["session_id"] = "owner-preview"
    from app.application.ai_chat.dialogue_memory import bind_chat_turn_context

    bind_chat_turn_context("所有者限定业务任务", actor.context)

    for module in (scope, artifact_files):
        monkeypatch.setattr(module, "get_app_data_dir", lambda: str(tmp_path))
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MODEL_USAGE_WALLET_BACKEND", "audit")
    monkeypatch.setenv("MODEL_USAGE_LEDGER_PATH", str(tmp_path / "usage.json"))
    monkeypatch.setenv("XCAGI_TOOL_IDEMPOTENCY_PATH", str(tmp_path / "tool.sqlite"))
    return actor


def workbooks():
    return [
        {
            "tool_id": "excel_analysis",
            "action": "export",
            "params": {"file_path": f"report{i}.xlsx", "rows": [{"quantity": i}]},
        }
        for i in (1, 2)
    ]


def test_owner_scope_runs_two_original_steps_and_reads_both_workbooks(business_owner):
    context = business_owner.context
    preview = draft_plan(workbooks(), context)
    plan, claims = confirmed_plan(preview["preview"], context)
    repo = InMemoryAgentRunRepository()
    runner = AgentOrchestrator(repository=repo)
    run = runner.start_run_from_plan(
        user_id=str(business_owner.user_id),
        message=plan.intent,
        plan=plan,
        runtime_context=context,
        owner_preapproval=claims,
    )
    assert run.status == "completed", (run.status, run.error, [step.output for step in run.steps])
    assert [step.status for step in run.steps] == ["completed", "completed"]
    assert [e.event_type for e in run.events].count("step.owner_preauthorized") == 2
    assert not any(e.event_type == "step.approved" for e in run.events)
    for expected, call in enumerate(run.tool_calls, start=1):
        assert call.output.get("success") is True
        content = read_verified_run_file(run.run_id, call.output["artifacts"][0])
        book = load_workbook(BytesIO(content), read_only=True)
        try:
            assert list(book.active.values) == [("quantity",), (expected,)]
        finally:
            book.close()
    replay = runner.start_run_from_plan(
        user_id=run.user_id,
        message=plan.intent,
        plan=plan,
        runtime_context=context,
        owner_preapproval=claims,
    )
    assert replay.run_id == run.run_id and len(replay.tool_calls) == 2
    from dataclasses import replace

    ordinary = runner.start_run_from_plan(
        user_id=run.user_id,
        message=plan.intent,
        plan=replace(plan, plan_id="ordinary-auto"),
        runtime_context={**context, "chat_approval_mode": "auto"},
    )
    assert ordinary.status == "waiting_user" and not ordinary.tool_calls


def test_owner_scope_requires_same_owner_session_and_current_policy(business_owner, trusted_actor):
    context = business_owner.context
    preview = draft_plan(workbooks(), context)
    with pytest.raises(ApprovalGrantError):
        confirmed_plan(preview["preview"], {**context, "conversation_id": "another"})
    new_session = trusted_actor(user_id=business_owner.user_id, tenant_id=business_owner.tenant_id)
    with pytest.raises(ApprovalGrantError):
        confirmed_plan(
            preview["preview"],
            {
                **new_session.context,
                "conversation_id": "owner-preview",
                "_conversation_revision": context["_conversation_revision"],
            },
        )
    member = trusted_actor(user_id=22, tenant_id=9)
    with pytest.raises(ApprovalGrantError):
        draft_plan(
            workbooks(),
            {
                **member.context,
                "conversation_id": "owner-preview",
                "_conversation_revision": context["_conversation_revision"],
            },
        )
    with pytest.raises(ApprovalGrantError):
        draft_plan([{"tool_id": "sales", "action": "confirm", "params": {}}], context)
    with business_owner.factory.begin() as db:
        db.get(Tenant, 9).owner_user_id = member.user_id
    with pytest.raises(ApprovalGrantError):
        confirmed_plan(preview["preview"], context)


def test_owner_preview_rejects_nonfinite_excel_cells_as_invalid_input(business_owner):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.fastapi_routes.domains.agent.agent_routes import router
    from app.middleware.error_handler import register_exception_handlers

    api = FastAPI()
    register_exception_handlers(api)
    api.include_router(router)
    with TestClient(api, headers=business_owner.headers) as client:
        # Valid JSON can encode a number too large for a finite Excel cell.
        response = client.post(
            "/api/agent/owner-plans/preview",
            content='{"conversation_id":"scope-http","workbooks":[{"name":"test",'
            '"rows":[{"quantity":1e400}]}]}',
            headers={"Content-Type": "application/json"},
        )
        assert response.status_code == 422, response.text


def test_http_preview_revoke_and_submit_share_sql_queue_and_run(business_owner, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.exc import OperationalError

    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
    from app.application.agent_orchestrator.task_execution_sql_repository import (
        SQLAlchemyTaskExecutionRepository,
    )
    from app.fastapi_routes.domains.agent import owner_plan_routes, route_support
    from app.fastapi_routes.domains.agent.agent_routes import router

    actor = business_owner
    runs = SQLAlchemyAgentRunRepository(session_factory=actor.factory)
    queue = SQLAlchemyTaskExecutionRepository(session_factory=actor.factory)
    monkeypatch.setattr(
        owner_plan_routes, "AgentOrchestrator", lambda: AgentOrchestrator(repository=runs)
    )
    monkeypatch.setattr(owner_plan_routes, "get_task_execution_repository", lambda: queue)
    monkeypatch.setattr(owner_plan_routes, "notify_agent_task_dispatcher", lambda: None)
    monkeypatch.setattr(route_support, "get_agent_run_repository", lambda: runs)
    monkeypatch.setattr(route_support, "get_task_execution_repository", lambda: queue)
    api = FastAPI()
    api.include_router(router)
    with TestClient(api, headers=actor.headers) as client:
        work = {
            "conversation_id": "scope-http",
            "workbooks": [{"name": "库存", "rows": [{"数量": 5}]}],
        }
        url = "/api/agent/owner-plans"

        def preview():
            response = client.post(f"{url}/preview", json=work)
            assert response.status_code == 200, response.text
            return response.json()["data"]

        def submission(scope):
            return {
                "conversation_id": work["conversation_id"],
                "preview": scope["preview"],
                "confirmed": True,
            }

        first = preview()
        assert client.post(f"{url}/{first['scope_id']}/revoke").status_code == 200
        assert client.post(url, json=submission(first)).status_code == 403
        second = preview()
        body = submission(second)
        assert client.post(url, json={**body, "confirmed": False}).status_code == 422

        def unavailable(*args, **kwargs):
            raise OperationalError("queue unavailable", (), OSError())

        # Opening the durable queue fails before admission. A write failure after
        # staging the run in the shared transaction must roll back both records.
        from app.application.agent_orchestrator import task_execution_repository as queue_module

        with monkeypatch.context() as outage:
            outage.setenv("XCAGI_AGENT_RUN_REQUIRE_DURABLE", "1")
            outage.setattr(queue_module, "_task_execution_repository", None)
            outage.setattr(queue_module, "SQLAlchemyTaskExecutionRepository", unavailable)
            outage.setattr(
                owner_plan_routes,
                "get_task_execution_repository",
                queue_module.get_task_execution_repository,
            )
            assert client.post(url, json=body).status_code == 503
        with monkeypatch.context() as outage:
            outage.setattr(queue, "enqueue_in_session", unavailable)
            assert client.post(url, json=body).status_code == 503
        assert not runs.list_recent(limit=2)
        assert queue.claim("check-atomic-admission", lease_seconds=120) is None
        accepted = client.post(url, json=body)
        assert accepted.status_code == 202, accepted.text
        assert "_owner_plan_grant" not in accepted.text
        run_id = accepted.json()["data"]["run_id"]
        repeated = client.post(url, json=body)
        assert repeated.status_code == 202 and repeated.json()["data"]["run_id"] == run_id
        run = runs.get(run_id)
        assert run.metadata["runtime_context"]["conversation_id"] == "scope-http"
        assert len(run.steps) == 1 and queue.get(run_id).state == "queued"
        assert client.post(f"{url}/{second['scope_id']}/revoke").status_code == 200
        from app.application.agent_orchestrator.owner_preauthorization import authorized_step

        assert (
            authorized_step(run, run.steps[0], run.metadata["runtime_context"], consume=True)
            is None
        )

        # A worker that already claimed the revoked run must still pause before the effect.
        from app.application.agent_orchestrator.task_dispatcher import AgentTaskDispatcher

        dispatcher = AgentTaskDispatcher(execution_repository=queue, run_repository=runs)
        claimed = queue.claim("owner-test", lease_seconds=120)
        assert claimed is not None and claimed.run_id == run_id
        dispatcher._execute_claim(claimed, "owner-test")
        assert not runs.get(run_id).tool_calls
        work["workbooks"].append({"name": "订单", "rows": [{"数量": 12}]})
        third = preview()
        response = client.post(url, json=submission(third))
        assert response.status_code == 202, response.text
        original_id = response.json()["data"]["run_id"]
        claim = queue.claim("owner-test", lease_seconds=120)
        assert claim is not None and claim.run_id == original_id
        dispatcher._execute_claim(claim, "owner-test")
        completed = runs.get(original_id)
        assert completed.status == "completed", (
            completed.error,
            [step.output for step in completed.steps],
        )
        assert queue.get(original_id).state == "succeeded"
        assert len(completed.tool_calls) == 2
        for call, expected in zip(completed.tool_calls, [5, 12], strict=True):
            artifact = call.output["artifacts"][0]
            book = load_workbook(
                BytesIO(read_verified_run_file(original_id, artifact)), read_only=True
            )
            try:
                assert list(book.active.values) == [("数量",), (expected,)]
            finally:
                book.close()


def test_each_authorization_is_current_bound_and_one_use(business_owner):
    from copy import deepcopy

    from app.application.agent_orchestrator.owner_preauthorization import authorized_step
    from app.db.models.agent_approval import AgentApprovalConsumption, AgentOwnerApprovalScope

    actor = business_owner
    scope = draft_plan(workbooks(), actor.context)
    plan, claims = confirmed_plan(scope["preview"], actor.context)
    runner = AgentOrchestrator(repository=InMemoryAgentRunRepository())
    run = runner.start_run_from_plan(
        user_id=str(actor.user_id),
        message=plan.intent,
        plan=plan,
        runtime_context=actor.context,
        owner_preapproval=claims,
        auto_execute=False,
    )
    step = deepcopy(run.steps[0])
    for changed in (100, True, 1.0):
        step.params["rows"] = [{"quantity": changed}]
        assert authorized_step(run, step, actor.context, consume=True) is None
    step = deepcopy(run.steps[0])
    step.step_id = run.steps[1].step_id
    assert authorized_step(run, step, actor.context, consume=True) is None
    assert authorized_step(run, run.steps[0], actor.context, consume=True) is not None
    assert authorized_step(run, run.steps[0], actor.context, consume=True) is None
    with actor.factory.begin() as db:
        assert db.query(AgentApprovalConsumption).filter_by(run_id=run.run_id).count() == 1
        db.get(AgentOwnerApprovalScope, claims["jti"]).expires_at = 0
    assert authorized_step(run, run.steps[1], actor.context, consume=True) is None
