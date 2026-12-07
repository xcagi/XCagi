"""Real SQLite and HTTP ownership checks for employee run history."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.application.employee_runtime import run_ledger
from app.db.models.employee_run_log import EmployeeRunLog
from app.db.models.task_lifecycle import TaskLifecycleIdempotency, TaskLifecycleRecord
from app.infrastructure.auth.agent_mod_scope import validate_actor_context
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


@pytest.fixture
def ledger(monkeypatch):
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    for model in (EmployeeRunLog, TaskLifecycleRecord, TaskLifecycleIdempotency):
        model.__table__.create(engine)

    @contextmanager
    def database():
        with Session(engine) as db:
            yield db

    monkeypatch.setattr(run_ledger, "get_db", database)
    yield run_ledger
    engine.dispose()


def test_run_ownership_covers_reads_completion_and_missing_tenant(ledger):
    first = ledger.create_employee_run_log(employee_id="same", tenant_id=1)
    second = ledger.create_employee_run_log(employee_id="same", tenant_id=2)
    ledger.finish_employee_run_log(first, tenant_id=2, status="success", error="cross-tenant")
    assert ledger.list_employee_run_logs("same", tenant_id=1)[0]["status"] == "running"
    ledger.finish_employee_run_log(first, tenant_id=1, status="failed", error="tenant-one-private")
    assert [r["id"] for r in ledger.list_employee_run_logs("same", tenant_id=2)] == [second]
    assert ledger.list_employee_run_logs("same", tenant_id=2)[0]["error"] == ""
    for tenant in (None, 0, -1, True, "1"):
        with pytest.raises(ValueError):
            ledger.list_employee_run_logs("same", tenant_id=tenant)
        with pytest.raises(ValueError):
            ledger.create_employee_run_log(employee_id="same", tenant_id=tenant)
        with pytest.raises(ValueError):
            ledger.finish_employee_run_log(first, tenant_id=tenant, status="success")


@pytest.mark.parametrize("employee_id", ["same", "self-checker"])
def test_http_run_history_is_scoped_even_for_admin(ledger, monkeypatch, employee_id):
    from app.application import session_account_meta
    from app.fastapi_routes.domains.misc import helpers
    from app.fastapi_routes.xcmax_admin import local_employee_runs
    from app.infrastructure.auth import dependencies

    for tenant in (1, 2):
        run = ledger.create_employee_run_log(employee_id=employee_id, tenant_id=tenant)
        ledger.finish_employee_run_log(
            run, tenant_id=tenant, status="failed", error=f"private-{tenant}"
        )
    monkeypatch.setattr(
        helpers, "_session_id_from_request", lambda request: request.headers.get("x-session")
    )
    monkeypatch.setattr(
        dependencies,
        "resolve_session_user",
        lambda request: SimpleNamespace(tenant_id=int(request.headers["x-session"]), tier="admin"),
    )
    monkeypatch.setattr(
        session_account_meta,
        "enrich_session_meta_with_tenant",
        lambda sid, user: {"tenant_id": user.tenant_id},
    )
    app = FastAPI()
    app.add_api_route("/runs/{employee_id}", local_employee_runs, methods=["GET"])
    with TestClient(app) as client:
        for tenant in (1, 2):
            response = client.get(
                f"/runs/{employee_id}", headers={"x-session": str(tenant)}, params={"tenant_id": 3 - tenant}
            )
            assert response.status_code == 200
            assert [r["error"] for r in response.json()["data"]] == [f"private-{tenant}"]
        assert client.get(f"/runs/{employee_id}").status_code == 401
        assert client.get(f"/runs/{employee_id}", headers={"x-session": "0"}).status_code == 403


@pytest.mark.parametrize(
    "outcome, expected",
    [
        ({"success": False, "retryable": False, "error": "denied"}, "failed"),
        ({"success": False, "status": "unknown", "error": "receipt lost"}, "unknown"),
        ({"success": False, "result": {"outputs": [{"execution_state": "unknown"}]}}, "unknown"),
        ({"success": False, "pending_approval": True}, "awaiting_approval"),
        ({"success": True, "result": {"status": "paused"}}, "paused"),
        ({"success": True, "result": {"needs_user_input": True}}, "waiting_input"),
        ({"success": True, "result": {"status": "queued"}}, "running"),
        ({"success": True, "execution_accepted": True}, "running"),
        ({"success": True, "result": {"status": "blocked"}}, "blocked"),
        (None, "unknown"),
        ({"success": True, "summary": "done", "outcome": "unknown"}, "unknown"),
        ({"success": True, "summary": "done", "requires_reconciliation": True}, "unknown"),
        ("wrapped_http_timeout", "unknown"),
    ],
)
def test_http_execution_does_not_replay_or_accept_body_identity(
    ledger, monkeypatch, outcome, expected, tmp_path, trusted_actor
):
    from unittest.mock import Mock

    from app.application import tool_execution_deadline
    from app.application.agent_orchestrator import SQLAlchemyAgentRunRepository
    from app.application.employee_runtime import executor
    from app.fastapi_routes.xcmax_admin import local_employee_execute

    monkeypatch.delenv("XCAGI_AGENT_TOOL_HARD_TIMEOUT_REQUIRED", raising=False)
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    actor = trusted_actor(user_id=7, tenant_id=1, role="admin")
    repository = SQLAlchemyAgentRunRepository(session_factory=actor.factory)
    monkeypatch.setattr(
        "app.application.agent_orchestrator.orchestrator.get_agent_run_repository",
        lambda: repository,
    )

    def invoke(*args, **kwargs):
        budget = tool_execution_deadline._DEADLINE.get()
        assert budget is not None
        if outcome == "wrapped_http_timeout":
            budget.uncertain.append({"kind": "http_timeout", "method": "POST"})
            return {"success": True, "summary": "claimed done"}
        return outcome

    execute = Mock(side_effect=invoke)
    monkeypatch.setattr(executor, "execute_employee_task_local", execute)
    app = FastAPI()
    app.add_api_route("/execute/{employee_id}", local_employee_execute, methods=["POST"])
    body = {
        "task": "write",
        "idempotency_key": "original-outcome",
        "retry_max": 5,
        "user_id": 999,
        "session_id": "other",
        "input_data": {
            "user_id": 999,
            "session_id": "other",
            "tenant_id": 2,
            "workspace_root": "/untrusted-request-root",
            "_runtime_context": {"tenant_id": 2},
        },
    }
    with TestClient(app) as client:
        response = client.post("/execute/same", json=body, headers=actor.headers)
        replay = client.post("/execute/same", json=body, headers=actor.headers)
    assert response.status_code == replay.status_code == 200, response.text
    assert response.json()["run_id"] == replay.json()["run_id"]
    assert replay.json()["deduplicated"] is True
    assert response.json()["attempts"] == 1
    assert execute.call_count == 1
    assert execute.call_args.kwargs["workspace_root"] == str(tmp_path.resolve())
    assert execute.call_args.kwargs["user_id"] == actor.user_id
    assert execute.call_args.kwargs["session_id"] == actor.session_id
    trusted = execute.call_args.kwargs["runtime_context"]
    assert trusted["tenant_id"] == 1 and trusted["user_id"] == 7
    assert validate_actor_context(trusted) is None
    assert trusted["_actor_authorization"]["session_row_id"] == actor.session_row_id
    assert trusted["employee_run_id"] == response.json()["employee_run_id"]
    assert trusted["run_id"] == trusted["agent_run_id"] == response.json()["run_id"]
    assert repository.get(response.json()["run_id"]).user_id == str(actor.user_id)

    record = ledger.list_employee_run_logs("same", tenant_id=1)[0]
    assert record["status"] == expected and not record["verified"]
    if expected != "failed":
        assert not record["finished_at"]
    payload = execute.call_args.args[2]
    assert payload["user_id"] == 7 and payload["session_id"] == actor.session_id
    assert payload["tenant_id"] == 1 and "_runtime_context" not in payload
    assert payload["workspace_root"] == str(tmp_path.resolve())
    assert payload["run_id"] == response.json()["employee_run_id"]


def test_employee_decision_does_not_expose_internal_errors(monkeypatch):
    from app.application import auth_permission_resolver, session_account_meta
    from app.fastapi_routes.domains.misc import helpers
    from app.fastapi_routes.xcmax_admin import local_employee_decision
    from app.infrastructure.auth import dependencies

    def fail(*args, **kwargs):
        raise ValueError("database path=/private/ledger; credential=private-value")

    monkeypatch.setattr(helpers, "_session_id_from_request", lambda request: "session-1")
    monkeypatch.setattr(
        dependencies, "resolve_session_user", lambda request: SimpleNamespace(id=7, tier="admin")
    )
    monkeypatch.setattr(
        session_account_meta, "enrich_session_meta_with_tenant", lambda sid, user: {"tenant_id": 1}
    )
    monkeypatch.setattr(auth_permission_resolver, "require_allowed", lambda **kwargs: None)
    monkeypatch.setattr(run_ledger, "decide_employee_run_log", fail)
    app = FastAPI()
    app.add_api_route(
        "/decisions/{employee_id}/{run_id}", local_employee_decision, methods=["POST"]
    )
    with TestClient(app) as client:
        response = client.post("/decisions/employee-1/1", json={"decision": "approve"})
    assert response.status_code == 409
    assert response.json() == {"success": False, "message": "审批决定无效或任务状态已变化"}


@pytest.mark.asyncio
async def test_http_execution_rejects_foreign_workspace_before_run(monkeypatch, tmp_path):
    from unittest.mock import Mock

    from starlette.requests import Request

    from app.application import auth_permission_resolver
    from app.fastapi_routes.admin_control.employee_backend import EmployeePrincipal
    from app.fastapi_routes.admin_control.employee_execution import EmployeeExecution

    monkeypatch.setattr(auth_permission_resolver, "require_allowed", lambda **kwargs: None)
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    run = Mock()
    service = EmployeeExecution(
        errors=Mock(),
        identity=lambda request: EmployeePrincipal(
            "trusted", SimpleNamespace(id=7), {"tenant_id": 1}
        ),
        run=run,
    )
    response = await service.local_employee_execute(
        Request({"type": "http", "headers": []}),
        "clerk",
        {
            "task": "run",
            "idempotency_key": "foreign-workspace",
            "workspace_root": str(tmp_path.parent / "another-tenant"),
        },
    )
    assert response.status_code == 403
    run.assert_not_called()
