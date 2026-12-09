"""Run the signed WMS backend against real ERP rows and two independent company sessions."""

import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from app.db.models.inventory import (
    InventoryLedger,
    InventoryTransaction,
    StorageLocation,
    Warehouse,
)
from app.db.models.product import Product
from app.db.models.user import Session as LoginSession
from app.domain.shared_services.inventory_service import InventoryService
from app.infrastructure.mods.install_receipts import mark_runtime_loaded
from app.infrastructure.tenant_scope import owned_tenant_scope
from app.mod_sdk import wms_workspace
from app.mod_sdk.mods_bus import import_mod_backend_py

MOD = "xcagi-wms"
URL = "/api/mod/" + MOD
SOURCE = Path(__file__).resolve().parents[2] / "mods" / "system" / MOD


@pytest.fixture
def floor(mod_accounts, signed_runtime_mod, monkeypatch):
    rights = {"shipment.view", "shipment.edit", "tool.inventory.inventory_count"}
    monkeypatch.setattr(
        "app.application.facades.session_facade.get_auth_service",
        lambda: SimpleNamespace(get_user_permissions=lambda _: rights),
    )
    root = signed_runtime_mod.install(mod_id=MOD, source=SOURCE, owner="")
    mark_runtime_loaded(MOD, mods_root=str(signed_runtime_mod.root), api_registered=True)
    for tenant in (1, 2):
        with owned_tenant_scope(tenant):
            with mod_accounts.sessions.begin() as db:
                login = db.query(LoginSession).filter_by(session_id=f"mod-session-{tenant}").one()
                login.entitled_mod_ids_json = json.dumps([MOD])
                db.add_all(
                    [
                        Product(id=tenant, tenant_id=tenant, name=f"零件-{tenant}", unit="箱"),
                        Warehouse(
                            id=tenant,
                            tenant_id=tenant,
                            name=f"成品仓-{tenant}",
                            code=f"WH-{tenant}",
                        ),
                    ]
                )
                db.flush()
                db.add(
                    StorageLocation(
                        id=tenant,
                        tenant_id=tenant,
                        warehouse_id=tenant,
                        code=f"A-{tenant}",
                        name=f"货架-{tenant}",
                    )
                )
            erp = InventoryService()
            movement = {
                "product_id": tenant,
                "warehouse_id": tenant,
                "batch_no": "B1",
                "location_id": tenant,
            }
            assert erp.inventory_in(**movement, quantity=10)["success"]
            assert erp.inventory_out(**movement, quantity=3)["success"]
    app = FastAPI()
    entry = import_mod_backend_py(str(root), MOD, "blueprints")
    entry.register_fastapi_routes(app, MOD)
    with TestClient(app) as client:
        client.cookies.set("session_id", "mod-session-1")
        yield client, rights


def test_pick_shortage_rework_handover_and_unchanged_stock(floor, mod_accounts):
    client, _ = floor
    sources = client.get(URL + "/sources").json()
    assert sources["total"] == 2
    pick, putaway = sources["data"]
    assert (pick["kind"], pick["quantity"], pick["unit"]) == ("pick", "3.0000", "箱")
    assert pick["location_code"] == "A-1" and putaway["kind"] == "putaway"
    body = {"source_id": pick["id"], "assignee": "一班", "wave": "W-01", "request_id": str(uuid4())}
    task = client.post(URL + "/tasks", json=body)
    assert task.status_code == 201, task.text
    assert client.post(URL + "/tasks", json=body).json() == task.json()
    task = task.json()
    actions = f"{URL}/tasks/{task['id']}/actions"
    update = {
        "expected_version": 1,
        "action": "report",
        "completed_quantity": "2",
        "reason": "一箱需复核",
    }
    assert client.post(actions, json=update).json()["status"] == "exception"
    assert len(client.post(actions, json=update).json()["history"]) == 2
    assert (
        client.post(
            actions, json={"expected_version": 2, "action": "rework", "reason": "复查货架"}
        ).json()["status"]
        == "assigned"
    )
    assert (
        client.post(
            actions, json={"expected_version": 3, "action": "report", "completed_quantity": "3"}
        ).json()["status"]
        == "reported"
    )
    closed = client.post(
        actions, json={"expected_version": 4, "action": "close", "handover_ref": "POD-1"}
    ).json()
    assert closed["status"] == "closed" and len(closed["history"]) == 5
    assert client.get(URL + "/sources").json()["data"][0]["task_id"] == task["id"]
    assert client.get(URL + "/tasks?wave=W-01&status=closed").json()["total"] == 1
    stock = client.get(URL + "/stock").json()["data"]
    assert len(stock) == 1 and stock[0]["quantity"] == "7.0000"
    with owned_tenant_scope(1), mod_accounts.sessions() as db:
        assert db.query(InventoryTransaction).filter_by(tenant_id=1).count() == 2


def test_stock_directories_count_preview_and_session_isolation(floor, mod_accounts):
    client, rights = floor
    assert [w["code"] for w in client.get(URL + "/warehouses").json()["data"]] == ["WH-1"]
    assert [b["code"] for b in client.get(URL + "/warehouses/1/locations").json()["data"]] == [
        "A-1"
    ]
    assert client.get(URL + "/warehouses/2/locations").json()["data"] == []
    stock = client.get(URL + "/stock?warehouse_id=1&location_id=1&keyword=零件").json()["data"][0]
    path = f"{URL}/stock/{stock['id']}"
    preview = client.post(path + "/count-preview", json={"actual_quantity": "6.75"})
    assert preview.status_code == 200, preview.text
    assert Decimal(str(preview.json()["diff"])) == Decimal("-0.25")
    assert len(preview.json()["baseline_version"]) == 64
    with owned_tenant_scope(1), mod_accounts.sessions() as db:
        assert db.get(InventoryLedger, stock["id"]).quantity == 7
    rights.remove("tool.inventory.inventory_count")
    assert client.get(URL + "/stock").json()["can_count"] is False
    assert client.post(path + "/count-preview", json={"actual_quantity": "6.75"}).status_code == 403
    rights.add("tool.inventory.inventory_count")
    source = client.get(URL + "/sources").json()["data"][0]
    client.cookies.set("session_id", "mod-session-2")
    assert all(row["warehouse_id"] == 2 for row in client.get(URL + "/sources").json()["data"])
    assert (
        client.post(
            URL + "/tasks",
            json={
                "source_id": source["id"],
                "wave": "W",
                "assignee": "B",
                "request_id": str(uuid4()),
            },
        ).status_code
        == 404
    )
    assert client.post(path + "/count-preview", json={"actual_quantity": "6.75"}).status_code == 404
    with mod_accounts.sessions.begin() as db:
        db.query(LoginSession).filter_by(
            session_id="mod-session-2"
        ).one().entitled_mod_ids_json = "[]"
    assert client.get(URL + "/stock").status_code == 403
    assert client.get(URL + "/tasks").status_code == 403


def test_tutorial_uses_validated_tutorial_tenant_and_requires_tenant_filter(floor, monkeypatch):
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": URL + "/stock",
            "headers": [(b"cookie", b"session_id=mod-session-1")],
            "state": {"tutorial_active": True, "tenant_id": 7101, "tutorial_tenant_id": 7101},
        }
    )
    tutorial, actor, _ = wms_workspace.access(request)
    assert (tutorial, actor[0]) == (7101, 1)
    assert wms_workspace.stock_directory(tutorial)["data"] == []
    request.state.tenant_id = 1
    with pytest.raises(HTTPException) as wrong_scope:
        wms_workspace.access(request)
    assert wrong_scope.value.status_code == 403
    request.state.tutorial_active = False
    monkeypatch.setattr(wms_workspace, "tenant_filter_installed", lambda: False)
    with pytest.raises(HTTPException) as disabled_filter:
        wms_workspace.access(request)
    assert disabled_filter.value.status_code == 503
