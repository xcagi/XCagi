"""Install the independently signed PMS package and exercise it through the desktop loader."""

import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db.models.tenant import Tenant
from app.db.models.user import Session
from app.enterprise.mod_entitlements import request_entitlement_scope, set_session_entitlements
from app.fastapi_routes.mods_routes import get_mods_router
from app.infrastructure.mods import mod_manager
from app.infrastructure.mods.manifest import parse_manifest, validate_dependencies
from app.infrastructure.mods.mod_auth import ModContextMiddleware
from app.infrastructure.mods.registry import ModRegistry
from app.mod_sdk import technology_workspace
from app.mod_sdk.host_profile import get_protected_client_mod_ids
from app.mod_sdk.industry_seed import open_industry_seed_mod_ids

MOD_ID = "xcagi-pms"
SOURCE = Path(__file__).resolve().parents[2] / "mods" / "system" / MOD_ID


def test_pms_is_optional_and_needs_the_supported_workspace_generation(monkeypatch):
    manifest = parse_manifest(str(SOURCE))
    assert manifest is not None and validate_dependencies(manifest, [])
    assert MOD_ID in get_protected_client_mod_ids()
    assert MOD_ID not in open_industry_seed_mod_ids()
    monkeypatch.delattr(technology_workspace, "PMS_WORKSPACE_API_VERSION")
    assert not validate_dependencies(manifest, [])


def test_signed_pms_install_uninstall_reinstall(mod_accounts, signed_runtime_mod, monkeypatch):
    package, _, _ = signed_runtime_mod.build_package(mod_id=MOD_ID, source=SOURCE)
    manager = mod_manager.ModManager(str(signed_runtime_mod.root))
    monkeypatch.setattr(mod_manager, "get_mod_manager", lambda: manager)
    monkeypatch.setattr(ModRegistry, "_instance", ModRegistry())
    with mod_accounts.sessions.begin() as db:
        db.get(Tenant, 1).owner_user_id = 1
        db.query(Session).filter_by(user_id=1).one().entitled_mod_ids_json = json.dumps([MOD_ID])
    app = FastAPI()
    app.include_router(get_mods_router())
    app.add_middleware(ModContextMiddleware)

    def install():
        with request_entitlement_scope():
            set_session_entitlements(
                market_user_id=101, market_username="SUNBIRD", entitled_client_mod_ids={MOD_ID}
            )
            ok, message, _ = manager.install_mod_package(package, owner_scope="tenant:1")
            assert ok, message
            assert mod_manager._register_single_mod_http_routes(app, manager, MOD_ID)

    projects = f"/api/mod/{MOD_ID}/workspace/projects"
    try:
        with TestClient(app, headers={"X-Session-ID": "mod-session-1"}) as client:
            install()
            metadata = client.get(f"/api/mods/runtime/{MOD_ID}")
            assert metadata.status_code == 200, metadata.text
            entry = metadata.json()["data"]["entry_url"]
            assert client.get(entry).status_code == 200
            assert client.get(entry.replace("index.js", "index.css")).status_code == 200
            created = client.post(projects, json={
                "code": "P1", "data": {"name": "门店开业", "manager": "张经理",
                                     "start_on": "2026-01-01", "due_on": "2026-02-01"}
            })
            assert created.status_code == 201, created.text
            removed = client.delete(f"/api/mods/{MOD_ID}")
            assert removed.status_code == 200 and removed.json()["success"], removed.text
            assert client.get(projects).status_code in (404, 503)
            assert MOD_ID not in {mod.id for mod in manager.list_loaded_mods()}
            install()
            reopened = client.get(projects)
            assert reopened.status_code == 200, reopened.text
            assert reopened.json()["records"] == [created.json()]
            with mod_accounts.sessions.begin() as db:
                db.query(Session).filter_by(user_id=1).one().entitled_mod_ids_json = "[]"
            assert client.get(entry).status_code == 403
            assert client.get(projects).status_code == 403
    finally:
        manager.unload_mod(MOD_ID)
