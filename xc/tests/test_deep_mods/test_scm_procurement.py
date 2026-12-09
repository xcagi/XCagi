"""Submit a signed SCM module's recommendation and verify the original ERP order."""

from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import db as host_db
from app.application.agent_orchestrator import AgentOrchestrator, InMemoryAgentRunRepository
from app.application.agent_orchestrator.approval_grant import (
    consume_approval_grant,
    issue_approval_grant,
)
from app.db import models
from app.db.models.user import Session as LoginSession
from app.domain.shared_services.purchase_service import PurchaseService
from app.fastapi_routes.domains.agent.route_support import authenticated_runtime_context
from app.infrastructure.auth.agent_principal import require_agent_principal
from app.infrastructure.mods.install_receipts import mark_runtime_loaded
from app.infrastructure.tenant_scope import owned_tenant_scope
from app.mod_sdk.mods_bus import import_mod_backend_py
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


def test_installed_scm_submits_one_verified_erp_draft(
    signed_runtime_mod, trusted_actor, tmp_path, monkeypatch, local_tools
):
    mod = "xcagi-scm"
    actor = trusted_actor(
        role="scm-buyer",
        mod_id=mod,
        permissions=["scm.plan.view", "tool.purchase.create_order", "tool.purchase.query_orders"],
    )
    monkeypatch.setattr(host_db, "SessionLocal", actor.factory)
    monkeypatch.setenv("MODEL_USAGE_LEDGER_PATH", str(tmp_path / "usage.json"))
    monkeypatch.setenv("MODEL_USAGE_WALLET_BACKEND", "audit")
    repository = InMemoryAgentRunRepository()
    monkeypatch.setattr(
        "app.application.agent_orchestrator.orchestrator.get_agent_run_repository",
        lambda: repository,
    )
    with actor.factory.begin() as db:
        db.get(LoginSession, actor.session_row_id).market_user_id = 7001
        db.get(models.User, actor.user_id).market_user_id = 7001
    with owned_tenant_scope(actor.tenant_id), actor.factory.begin() as db:
        db.add(models.Product(id=1, name="轴承", unit="件", min_stock=5, max_stock=12))
        db.add(models.Warehouse(id=1, name="收货仓", code="WH01"))
        db.add(models.Supplier(id=1, code="B01", name="协作厂", status="active"))
    with owned_tenant_scope(actor.tenant_id + 1), actor.factory.begin() as db:
        db.add(models.Warehouse(id=2, name="其他企业仓", code="WH02"))
        db.add(models.Supplier(id=2, code="OTHER", name="其他企业", status="active"))

    source = Path(__file__).resolve().parents[2] / "mods" / "system" / mod
    installed = signed_runtime_mod.install(mod_id=mod, source=source, owner="")
    mark_runtime_loaded(mod, mods_root=str(signed_runtime_mod.root), api_registered=True)
    app = FastAPI()
    import_mod_backend_py(str(installed), mod, "blueprints").register_fastapi_routes(app, mod)
    base = f"/api/mod/{mod}"
    with TestClient(app, headers=actor.headers) as client:
        assert [row["id"] for row in client.get(base + "/suppliers?q=B0").json()["data"]] == [1]
        assert client.get(base + "/suppliers?q=OTHER").json()["data"] == []
        (row,) = client.get(base + "/plan").json()["data"]
        draft = {
            "product_id": row["product_id"],
            "supplier_id": 1,
            "warehouse_id": 1,
            "quantity": row["net_quantity"],
            "unit_price": "2.7500",
            "request_id": str(uuid4()),
        }
        assert client.post(base + "/drafts", json=dict(draft, supplier_id=2)).status_code == 404
        assert client.post(base + "/drafts", json=dict(draft, quantity=3)).status_code == 409
        assert client.post(base + "/drafts", json={**draft, "warehouse_id": 2}).status_code == 404
        requested = client.post(base + "/drafts", json=draft)
        assert requested.status_code == 202, requested.text
        assert requested.json()["pending_approval"]
        run = repository.get(requested.json()["run_id"])
        repeat = client.post(base + "/drafts", json=draft)
        assert repeat.status_code == 202
        assert repeat.json()["approval_request_id"] == requested.json()["approval_request_id"]
        assert repeat.json()["run_id"] == run.run_id
        with owned_tenant_scope(actor.tenant_id), actor.factory() as db:
            assert db.query(models.PurchaseOrder).count() == 0

        orchestrator = AgentOrchestrator(repository=repository)
        principal_id = str(actor.user_id)
        grant = issue_approval_grant(run, principal_id=principal_id)
        claims = consume_approval_grant(grant["grant"], run=run, principal_id=principal_id)
        principal = require_agent_principal(actor.request, x_user_id=None)
        staged = orchestrator.stage_approved_run(
            run.run_id,
            approved_by=principal_id,
            approved_step_id=claims["step_id"],
            runtime_context=authenticated_runtime_context({}, principal),
            approval_claims=claims,
            authenticated_binding=principal.mod_authorization,
            authenticated_actor_binding=principal.actor_authorization,
        )
        assert staged.status == "queued"
        completed = orchestrator.execute_dispatched_run(run.run_id)
        assert completed.status == "completed", completed.to_dict()
        assert completed.tool_calls[0].metadata["verification"]["accepted"]
        with owned_tenant_scope(actor.tenant_id), actor.factory() as db:
            order = db.query(models.PurchaseOrder).one()
            (line,) = order.items
            ids = order.id, line.id
            assert order.warehouse_id == 1
            assert order.status == "draft" and order.supplier_id == 1
            assert line.quantity == 12 and line.unit == "件" and line.amount == Decimal("33.00")
            assert db.query(models.PurchaseInbound).count() == 0

        def read_original_after_plan_changed():
            recovered = client.post(base + "/drafts", json=draft)
            assert recovered.status_code == 200, recovered.text
            receipt = recovered.json()
            assert receipt["run_id"] == run.run_id and receipt["deduplicated"]
            assert receipt["success"] and receipt["data"]["id"] == ids[0]
            assert receipt["request_id"] == draft["request_id"]

        # A receipt read may neither republish the original task nor dispatch a tool.
        def unexpected_write(*args, **kwargs):
            raise AssertionError("original receipt read attempted to publish or execute")

        monkeypatch.setattr(AgentOrchestrator, "create_task_run", unexpected_write)
        monkeypatch.setattr(AgentOrchestrator, "execute_dispatched_run", unexpected_write)
        with owned_tenant_scope(actor.tenant_id):
            erp = PurchaseService()
            assert erp.approve_purchase_order(ids[0], principal_id)["success"]
            covered = client.get(base + "/plan").json()["data"][0]
            assert Decimal(covered["open_quantity"]) == 12 and Decimal(covered["net_quantity"]) == 0
            read_original_after_plan_changed()
            stale = client.post(base + "/drafts", json=dict(draft, request_id=str(uuid4())))
            assert stale.status_code == 409
            conflict = client.post(base + "/drafts", json=dict(draft, unit_price="3.00"))
            assert conflict.status_code == 409
            assert conflict.json()["error_code"] == "task_idempotency_conflict"
            result = erp.create_purchase_inbound(
                {
                    "order_id": ids[0],
                    "supplier_id": 1,
                    "warehouse_id": 1,
                    "items": [
                        {
                            "order_item_id": ids[1],
                            "product_id": 1,
                            "quantity": 12,
                            "unit": "件",
                            "unit_price": "2.7500",
                        }
                    ],
                }
            )
            assert result["success"], result
        assert client.get(base + "/plan").json()["total"] == 0
        read_original_after_plan_changed()
        with owned_tenant_scope(actor.tenant_id), actor.factory() as db:
            assert db.query(models.PurchaseOrder).count() == 1
            assert db.query(models.PurchaseInbound).count() == 1

        # Project a stored unresolved outcome without recreating a completed order.
        completed.metadata["recovery"] = {"state": "manual_reconciliation_required"}
        repository.save(completed)
        unknown = client.post(base + "/drafts", json=draft)
        assert unknown.status_code == 202, unknown.text
        assert unknown.json()["run_id"] == run.run_id and unknown.json()["reconciliation_required"]
        assert unknown.json()["success"] is False

        other = trusted_actor(role="scm-buyer", tenant_id=actor.tenant_id + 1, mod_id=mod)
        foreign = client.post(base + "/drafts", headers=other.headers, json=draft)
        assert foreign.status_code in (403, 404)
        assert run.run_id not in foreign.text
        with actor.factory.begin() as db:
            db.get(LoginSession, actor.session_row_id).entitled_mod_ids_json = "[]"
        denied = client.post(base + "/drafts", json=draft)
        assert denied.status_code == 403 and run.run_id not in denied.text
