"""Exercise installed CRM packages, actual session entitlements and isolated case files."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db.models.purchase_unit import PurchaseUnit
from app.db.models.user import Session as UserSession
from app.infrastructure.mods.install_receipts import mark_runtime_loaded
from app.mod_sdk import crm_workspace
from app.mod_sdk.mods_bus import import_mod_backend_py

CORE = "xcagi-crm"
ADDON = "xcagi-crm-after-sales"
BASE = f"/api/mod/{ADDON}"
SOURCES = Path(__file__).resolve().parents[2] / "mods" / "system"


def grant(accounts, tenant, rights):
    with accounts.sessions.begin() as db:
        row = db.query(UserSession).filter_by(session_id=f"mod-session-{tenant}").one()
        row.entitled_mod_ids_json = json.dumps(rights)


@pytest.fixture
def cases(mod_accounts, signed_runtime_mod, monkeypatch):
    permissions = {"customer.view", "customer.edit"}
    monkeypatch.setattr(
        crm_workspace,
        "get_auth_service",
        lambda: SimpleNamespace(
            get_user_permissions=lambda _user: permissions,
        ),
    )
    for mid in (CORE, ADDON):
        signed_runtime_mod.install(mod_id=mid, source=SOURCES / mid, owner="")
        mark_runtime_loaded(mid, mods_root=str(signed_runtime_mod.root), api_registered=True)
    for tenant in (1, 2):
        grant(mod_accounts, tenant, [CORE, ADDON])
        with mod_accounts.sessions.begin() as db:
            db.add(PurchaseUnit(id=tenant, unit_name=f"业务客户-{tenant}", tenant_id=tenant))
    app = FastAPI()
    entry = import_mod_backend_py(str(signed_runtime_mod.root / ADDON), ADDON, "blueprints")
    entry.register_fastapi_routes(app, ADDON)
    with TestClient(app) as client:
        client.cookies.set("session_id", "mod-session-1")
        yield client, permissions


def draft(**overrides):
    return {
        "request_id": str(uuid4()),
        "customer_id": 1,
        "subject": "设备停机",
        "description": "初检无法启动",
        "priority": "urgent",
    } | overrides


def test_ticket_lifecycle_retries_and_permission_revocation(cases, mod_accounts):
    client, permissions = cases
    assert [r["id"] for r in client.get(BASE + "/customers").json()["data"]] == [1]
    assert client.post(BASE + "/tickets", json=draft(customer_id=2)).status_code == 404
    body = draft()
    path = BASE + "/tickets"
    first = client.post(path, json=body)
    assert first.status_code == 201, first.text
    ticket = first.json()
    assert ticket["customer_name"] == "业务客户-1"
    assert client.post(path, json=body).json() == ticket
    assert client.post(path, json=body | {"subject": "其他问题"}).status_code == 409
    assert client.get(path).json()["total"] == 1
    actions = f"{path}/{ticket['id']}/actions"
    claim = {"status": "processing", "expected_version": 1, "note": "已受理"}
    assert client.post(actions, json=claim | {"status": "closed"}).status_code == 409
    permissions.remove("customer.edit")
    assert client.get(path).json()["can_edit"] is False
    assert client.post(actions, json=claim).status_code == 403
    permissions.add("customer.edit")
    assert client.post(actions, json=claim).json()["status"] == "processing"
    assert len(client.post(actions, json=claim).json()["history"]) == 2
    fix = {"status": "resolved", "expected_version": 2, "note": "已修复"}
    assert client.post(actions, json=fix).json()["status"] == "resolved"
    feedback = {
        "status": "processing",
        "expected_version": 3,
        "note": "客户反馈仍需调整",
        "satisfaction": "dissatisfied",
    }
    assert client.post(actions, json=feedback).json()["version"] == 4
    client.post(actions, json=fix | {"expected_version": 4})
    close = {
        "status": "closed",
        "expected_version": 5,
        "note": "客户回访确认",
        "satisfaction": "satisfied",
    }
    result = client.post(actions, json=close).json()
    assert result["status"] == "closed" and len(result["history"]) == 6
    assert result["history"][-1]["satisfaction"] == "satisfied"
    assert result["history"][-1]["actor_id"] == 1
    assert client.get(path + "?status=open").json()["total"] == 0
    assert client.post(actions, json=claim | {"expected_version": 6}).status_code == 409
    for rights in ([CORE], [ADDON]):
        grant(mod_accounts, 1, rights)
        assert client.get(path).status_code == 403
        assert client.get(BASE + "/customers").status_code == 403
        assert client.post(actions, json=close).status_code == 403
    client.cookies.set("session_id", "mod-session-2")
    assert client.get(path).json()["total"] == 0
    assert client.get(path + "/1").status_code == 404
    assert client.post(actions, json=close).status_code == 404
    client.cookies.clear()
    assert client.get(path).status_code in (401, 403)


def test_concurrent_ticket_actions_have_one_receipt(cases):
    client, _ = cases
    ticket = client.post(BASE + "/tickets", json=draft()).json()
    actions = f"{BASE}/tickets/{ticket['id']}/actions"

    def claim(note):
        return client.post(
            actions, json={"status": "processing", "note": note, "expected_version": 1}
        )

    with ThreadPoolExecutor(max_workers=2) as workers:
        responses = list(workers.map(claim, ("甲已受理", "乙已受理")))
    assert sorted(row.status_code for row in responses) == [200, 409]
    assert len(client.get(f"{BASE}/tickets/{ticket['id']}").json()["history"]) == 2
