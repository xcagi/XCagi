"""A registered count must reconcile to its own tenant's committed adjustment."""

import json
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
from app.application.agent_orchestrator.task_execution_sql_repository import (
    SQLAlchemyTaskExecutionRepository,
)
from app.application.rbac_app_service import RbacAppService
from app.db.models import InventoryLedger, InventoryTransaction, Product, Warehouse
from app.db.models.approval import ApprovalRequest
from app.db.models.user import Session as LoginSession
from app.domain.shared_services.ai_action_audit_service import ensure_ai_action_audit_table
from app.fastapi_routes import approval
from app.infrastructure.tenant_scope import tenant_scope
from app.mod_sdk import wms_workspace
from app.mod_sdk.mods_bus import import_mod_backend_py
from tests.fixtures.backend_ci_isolation import trusted_actors_on_engine
from tests.fixtures.task_admission import admission_sessions as admission_sessions


@pytest.fixture
def trusted_actor(monkeypatch, admission_sessions):
    with admission_sessions() as db:
        engine = db.get_bind()
    # TestClient mounts only these routers; create the production startup audit table.
    ensure_ai_action_audit_table(engine)
    yield from trusted_actors_on_engine(engine, monkeypatch)


@pytest.mark.parametrize("revoke", [False, True], ids=["approved", "revoked"])
def test_confirmed_inventory_count_is_approved_posted_verified_and_replayed(
    trusted_actor, monkeypatch, tmp_path, revoke
):
    monkeypatch.setenv("XCAGI_AUTONOMY_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("XCAGI_AUTONOMY_AUDIT_DB_PATH", str(tmp_path / "audit.sqlite"))
    # Create the role through the normal platform RBAC seed and assignment services.
    rbac = RbacAppService()
    rbac.seed_missing_permissions()
    rbac.create_role(
        "wms_counter",
        "盘点员",
        [
            "shipment.view",
            "shipment.edit",
            "tool.inventory.inventory_count",
            "approval.workflow",
        ],
    )
    actor = trusted_actor(user_id=7, role="wms_counter", tenant_id=7)
    with actor.factory.begin() as db:
        session = db.get(LoginSession, actor.session_row_id)
        session.tenant_id = actor.tenant_id
        session.market_user_id = actor.user_id
        session.entitled_mod_ids_json = json.dumps(["xcagi-wms"])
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
    # This test exercises the installed route under an already verified install.
    # The signed-package suite tests installation, entitlement and asset revocation.
    source = Path(__file__).resolve().parents[2] / "mods/system/xcagi-wms"
    import_mod_backend_py(str(source), "xcagi-wms", "blueprints").register_fastapi_routes(
        app, "xcagi-wms"
    )
    monkeypatch.setattr(
        wms_workspace,
        "authorized_install",
        lambda request, mod_id: ({}, {"required_entitlement_mod_ids": ["xcagi-wms"]}, "tenant:7"),
    )
    app.include_router(approval.router)

    with tenant_scope(7), TestClient(app, headers=actor.headers) as client:
        with actor.factory.begin() as db:
            product = Product(name="WMS 测试产品", model_number="WMS-7", tenant_id=7)
            warehouse = Warehouse(name="主仓", code="WMS7", tenant_id=7)
            db.add_all([product, warehouse])
            db.flush()
            ledger = InventoryLedger(
                product_id=product.id,
                warehouse_id=warehouse.id,
                tenant_id=7,
                quantity=10,
                available_quantity=8,
                reserved_quantity=2,
                batch_no="B-7",
            )
            db.add(ledger)
            db.flush()
            stock_url = f"/api/mod/xcagi-wms/stock/{ledger.id}"

        viewer = trusted_actor(user_id=8, role="viewer", tenant_id=7)
        actual = {"actual_quantity": "9.0025"}
        assert (
            client.post(
                stock_url + "/count-preview", json=actual, headers=viewer.headers
            ).status_code
            == 403
        )
        preview = client.post(stock_url + "/count-preview", json=actual)
        assert preview.status_code == 200, preview.text
        body = {
            **actual,
            "baseline_version": preview.json()["baseline_version"],
            "request_id": str(uuid4()),
        }
        assert (
            client.post(stock_url + "/count", json=body, headers=viewer.headers).status_code == 403
        )
        initial = client.post(
            stock_url + "/count",
            json=body,
            headers={"X-XCAGI-Active-Mod-Id": "stale-client-selection"},
        )
        assert initial.status_code == 202, initial.text
        response = initial.json()
        assert response["pending_approval"], response
        run_id = response["agent_run_id"]
        with actor.factory() as db:
            assert db.query(InventoryTransaction).count() == 0
            request_id = (
                db.query(ApprovalRequest)
                .filter_by(request_no=response["approval_request_id"])
                .one()
                .id
            )
        pending = runs.get(run_id)
        binding = pending.metadata["runtime_context"]["_mod_authorization"]
        assert binding["mod_id"] == "xcagi-wms"
        if revoke:
            with actor.factory.begin() as db:
                db.get(LoginSession, actor.session_row_id).entitled_mod_ids_json = "[]"
        approved = client.post(f"/api/approval/requests/{request_id}/approve", json={})
        if revoke:
            assert 200 < approved.status_code < 500, approved.text
            assert runs.get(run_id).status != "completed"
            with actor.factory() as db:
                assert db.query(InventoryTransaction).count() == 0
                assert db.query(InventoryLedger).one().quantity == 10
            return
        run = runs.get(run_id)
        assert approved.status_code == 200, (run.status, run.error)
        assert run.status == "completed", (run.status, run.final_output, run.steps[0])
        verification = run.final_output["verification"]["steps"][0]
        assert (
            verification["accepted"] and verification["code"] == "result_inventory_count_verified"
        )
        replay = client.post(stock_url + "/count", json=body)
        assert replay.status_code == 200, replay.text
        assert replay.json()["agent_run_id"] == run_id
        with actor.factory() as db:
            movement = db.query(InventoryTransaction).one()
            assert movement.id == verification["checks"][0]["evidence"]["movement_id"]
            assert movement.quantity == Decimal("-0.9975")
            assert movement.before_quantity == 10 and movement.after_quantity == Decimal("9.0025")
            ledger = db.query(InventoryLedger).one()
            assert ledger.quantity == Decimal("9.0025") and ledger.available_quantity == Decimal(
                "7.0025"
            )
            assert ledger.reserved_quantity == Decimal("2")
