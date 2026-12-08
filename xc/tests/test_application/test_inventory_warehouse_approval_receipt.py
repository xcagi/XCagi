"""Follow a registered warehouse command through approval and its durable result."""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
from app.application.agent_orchestrator.task_execution_sql_repository import (
    SQLAlchemyTaskExecutionRepository,
)
from app.db.models import Warehouse
from app.db.models.approval import ApprovalRequest
from app.fastapi_routes import approval, inventory
from app.infrastructure.tenant_scope import tenant_scope
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


def test_fresh_warehouse_request_is_applied_once_after_original_approval(
    trusted_actor, monkeypatch, tmp_path
):
    actor = trusted_actor(user_id=7, role="admin", tenant_id=7)
    runs = SQLAlchemyAgentRunRepository(session_factory=actor.factory)
    tasks = SQLAlchemyTaskExecutionRepository(session_factory=actor.factory)
    monkeypatch.setattr(
        "app.application.agent_orchestrator.run_repository._agent_run_repository", runs
    )
    monkeypatch.setattr(
        "app.application.agent_orchestrator.task_execution_repository._task_execution_repository",
        tasks,
    )
    monkeypatch.setenv("MODEL_USAGE_LEDGER_PATH", str(tmp_path / "usage.json"))
    monkeypatch.setenv("XCAGI_TOOL_IDEMPOTENCY_PATH", str(tmp_path / "tool-claims.sqlite"))
    app = FastAPI()
    app.include_router(inventory.router)
    app.include_router(approval.router)
    headers = {**actor.headers, "Idempotency-Key": "tenant-warehouse-test"}

    with tenant_scope(7), TestClient(app, headers=headers) as client:
        initial = client.post("/api/inventory/setup/warehouse")
        assert initial.status_code == 202
        receipt = initial.json()
        assert receipt["pending_approval"]
        run_id = receipt["agent_run_id"]
        assert runs.get(run_id).status == "waiting_user"
        with actor.factory() as db:
            assert db.query(Warehouse).count() == 0
            request_id = (
                db.query(ApprovalRequest)
                .filter_by(request_no=receipt["approval_request_id"])
                .one()
                .id
            )

        approved = client.post(f"/api/approval/requests/{request_id}/approve", json={})
        assert approved.status_code == 200
        assert approved.json()["data"]["workflow_execution"]["agent_run_id"] == run_id
        saved = runs.get(run_id)
        assert saved.status == "completed"
        verification = saved.final_output["verification"]["steps"][0]
        assert verification["accepted"]
        assert verification["code"] == "result_inventory_warehouse_verified"
        evidence = verification["checks"][0]["evidence"]

        replay = client.post("/api/inventory/setup/warehouse")
        assert replay.json()["agent_run_id"] == run_id
        with actor.factory() as db:
            row = db.query(Warehouse).one()
            assert (row.id, row.tenant_id, row.status) == (evidence["warehouse_id"], 7, "active")
