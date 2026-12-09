"""Install HRM with a test signing key and exercise its mounted routes and shared roster."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db.models.tenant import Tenant
from app.db.models.user import Session as LoginSession
from app.enterprise.mod_entitlements import request_entitlement_scope, set_session_entitlements
from app.fastapi_routes.mods_routes import get_mods_router
from app.infrastructure.mods import mod_manager
from app.infrastructure.mods.registry import ModRegistry
from app.mod_sdk.mods_bus import import_mod_backend_py
from tests.test_deep_mods.runtime_browser import run_signed_workspace_in_chromium

MOD = "xcagi-hrm"
API = f"/api/mod/{MOD}"
EMPLOYEES = API + "/employees"
ATTENDANCE = "/api/mods/attendance-industry/employees"
MODS = Path(__file__).resolve().parents[2] / "mods" / "system"


def grant(accounts, uid, ids):
    with accounts.sessions.begin() as db:
        row = db.query(LoginSession).filter_by(session_id=f"mod-session-{uid}").one()
        row.entitled_mod_ids_json = json.dumps(ids)


@pytest.fixture
def hrm(mod_accounts, signed_runtime_mod, tmp_path, monkeypatch, request):
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "data"))
    with mod_accounts.sessions.begin() as db:
        db.get(Tenant, 1).owner_user_id = 1
        db.get(Tenant, 2).owner_user_id = 2
    for uid in (1, 2):
        grant(mod_accounts, uid, [MOD])
    manager = mod_manager.ModManager(str(signed_runtime_mod.root))
    monkeypatch.setattr(mod_manager, "get_mod_manager", lambda: manager)
    monkeypatch.setattr(ModRegistry, "_instance", ModRegistry())
    package, _, _ = signed_runtime_mod.build_package(mod_id=MOD, source=MODS / MOD)
    app = FastAPI()
    app.include_router(get_mods_router())
    attendance = import_mod_backend_py(
        str(MODS / "attendance-industry"), "attendance-industry", "blueprints"
    )
    attendance.register_fastapi_routes(app, "attendance-industry")

    def install():
        with request_entitlement_scope():
            set_session_entitlements(
                market_user_id=101, market_username="SUNBIRD", entitled_client_mod_ids={MOD}
            )
            ok, message, _ = manager.install_mod_package(
                package, owner_scope=getattr(request, "param", "tenant:1")
            )
            assert ok, message
            assert mod_manager._register_single_mod_http_routes(app, manager, MOD)

    with TestClient(app, headers={"X-Session-ID": "mod-session-1"}) as client:
        assert client.get(EMPLOYEES).status_code == 404
        install()
        try:
            yield app, client, install
        finally:
            manager.unload_mod(MOD)


def onboarding(**changes):
    return {
        "employee_name": "测试员工",
        "employee_no": "P1-01",
        "department": "研发部",
        "position": "工程师",
        "reason": "人工登记",
        "confirmed": True,
        "request_id": str(uuid4()),
    } | changes


def data(response):
    assert response.is_success, response.text
    return response.json()["data"]


def test_lifecycle_shared_with_attendance_and_restored_after_reinstall(hrm):
    _, client, install = hrm
    legacy = data(
        client.post(ATTENDANCE, json={"employee_name": "既有人员", "department": "采购部"})
    )
    assert data(client.get(EMPLOYEES, params={"q": "既有"}))["items"][0]["id"] == legacy["id"]

    hire = onboarding()
    with ThreadPoolExecutor(max_workers=2) as pool:
        hires = list(pool.map(lambda _: data(client.post(EMPLOYEES, json=hire)), range(2)))
    employee = hires[0]
    assert employee["id"] == hires[1]["id"]
    path = f"{EMPLOYEES}/{employee['id']}"
    assert client.delete(f"{ATTENDANCE}/{employee['id']}").status_code == 409
    assert client.post(EMPLOYEES, json=hire | {"employee_no": "changed"}).status_code == 409
    assert {r["id"] for r in data(client.get(ATTENDANCE))["items"]} == {
        legacy["id"],
        employee["id"],
    }
    transfer = {
        "department": "交付部",
        "position": "主管",
        "reason": "人工调岗",
        "request_id": str(uuid4()),
        "revision": employee["revision"],
        "confirmed": True,
    }
    moved = data(client.post(path + "/transfer", json=transfer))
    assert data(client.post(path + "/transfer", json=transfer))["id"] == moved["id"]
    assert (
        client.post(
            path + "/transfer", json=transfer | {"request_id": str(uuid4()), "position": "经理"}
        ).status_code
        == 409
    )
    assert (
        data(client.get(ATTENDANCE, params={"search": "P1-01"}))["items"][0]["position"] == "主管"
    )
    assert {"department": "交付部", "employee_count": 1}.items() <= next(
        r for r in data(client.get(API + "/departments"))["items"] if r["department"] == "交付部"
    ).items()

    leave = {
        "reason": "手续办结",
        "confirmed": True,
        "request_id": str(uuid4()),
        "revision": moved["revision"],
    }
    offboarded = data(client.post(path + "/offboard", json=leave))
    assert offboarded["status"] == "departed"
    assert data(client.post(path + "/offboard", json=leave))["id"] == employee["id"]
    assert data(client.get(API + "/summary"))["active"] == 1
    assert data(client.get(EMPLOYEES, params={"q": "P1-01", "status": "departed"}))["total"] == 1
    assert data(client.get(ATTENDANCE, params={"search": "P1-01"}))["items"] == []
    before = data(client.get(path + "/history"))["items"]
    assert [r["reason"] for r in before] == ["手续办结", "人工调岗", "人工登记"]
    assert all(r["actor"] and r["occurred_at"] for r in before)

    removed = client.delete(f"/api/mods/{MOD}")
    assert removed.is_success and removed.json()["success"], removed.text
    assert client.get(EMPLOYEES).status_code == 404
    install()
    assert data(client.get(path + "/history"))["items"] == before


@pytest.mark.parametrize("hrm", [""], indirect=True, ids=["shared-desktop"])
def test_session_isolation_manual_confirmation_and_revocation(hrm, mod_accounts):
    app, client, _ = hrm
    with TestClient(app) as anon:
        assert anon.get(EMPLOYEES).status_code == 401
    for confirmed in (False, None):
        body = onboarding(confirmed=confirmed)
        assert client.post(EMPLOYEES, json=body).status_code in (400, 422)
    assert data(client.get(EMPLOYEES))["total"] == 0
    employee = data(client.post(EMPLOYEES, json=onboarding()))
    path = f"{EMPLOYEES}/{employee['id']}"
    runtime = f"/api/mods/runtime/{MOD}"
    metadata = data(client.get(runtime))
    assert metadata["routes"][0]["path"] == f"/mod/{MOD}/workspace"
    assert client.get(metadata["entry_url"]).is_success
    client.headers["X-Session-ID"] = "mod-session-2"
    assert data(client.get(EMPLOYEES))["total"] == 0
    assert client.get(path + "/history").status_code == 404
    assert (
        client.post(
            path + "/offboard",
            json={
                "revision": employee["revision"],
                "reason": "测试",
                "confirmed": True,
                "request_id": str(uuid4()),
            },
        ).status_code
        == 404
    )
    with mod_accounts.sessions.begin() as db:
        db.get(Tenant, 2).owner_user_id = None
    assert client.post(EMPLOYEES, json=onboarding()).status_code == 403
    grant(mod_accounts, 1, [])
    client.headers["X-Session-ID"] = "mod-session-1"
    for resource in (EMPLOYEES, path + "/history", runtime, metadata["entry_url"]):
        assert client.get(resource).status_code == 403


def test_hrm_installation_requires_compatible_host(monkeypatch):
    from app.infrastructure.mods.manifest import parse_manifest, validate_dependencies
    from app.mod_sdk import hrm_workspace
    from app.mod_sdk.host_profile import get_protected_client_mod_ids
    from app.mod_sdk.industry_baseline import build_industry_baseline_plan
    from app.mod_sdk.industry_seed import open_industry_seed_mod_ids

    meta = parse_manifest(str(MODS / MOD))
    assert validate_dependencies(meta, [])
    monkeypatch.setattr(hrm_workspace, "HRM_WORKSPACE_API_VERSION", 2)
    assert not validate_dependencies(meta, ["host:hrm-workspace"])
    assert MOD in get_protected_client_mod_ids()
    assert MOD not in open_industry_seed_mod_ids()
    assert MOD not in build_industry_baseline_plan("通用")["required_mod_ids"]


def test_signed_hrm_workspace_in_chromium(hrm, tmp_path):
    run_signed_workspace_in_chromium(hrm[0], tmp_path, MOD, Path(__file__).with_name("hrm_workspace_browser.cjs"))
