"""Verify the optional WMS system's signed desktop installation and account scope."""

import hashlib
import json
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.db.models import Permission, Role, User
from app.db.models.user import Session
from app.enterprise.mod_entitlements import request_entitlement_scope, set_session_entitlements
from app.fastapi_routes.mods_routes import get_mods_router
from app.infrastructure.mods import mod_manager
from app.infrastructure.mods.manifest import parse_manifest, validate_dependencies
from app.infrastructure.mods.registry import ModRegistry
from app.mod_sdk.host_profile import get_protected_client_mod_ids
from app.mod_sdk.industry_baseline import (
    build_industry_baseline_plan,
    load_industry_baseline_document,
)
from app.mod_sdk.industry_seed import open_industry_seed_mod_ids
from app.mod_sdk.product_skus import package_stage_mod_ids

WMS = "xcagi-wms"
ERP = "xcagi-erp-domain-bridge"
SOURCE = Path(__file__).resolve().parents[2] / "mods" / "system" / WMS


def test_optional_wms_requires_erp_and_host_api(monkeypatch):
    from app.mod_sdk import wms_workspace

    metadata = parse_manifest(str(SOURCE))
    assert metadata and metadata.scope == "global" and not metadata.industry
    assert WMS in load_industry_baseline_document()["system_mod_ids"]
    assert WMS in get_protected_client_mod_ids()
    assert WMS not in open_industry_seed_mod_ids()
    assert WMS not in build_industry_baseline_plan("仓储配送")["required_mod_ids"]
    assert WMS not in package_stage_mod_ids("enterprise")

    assert validate_dependencies(metadata, [ERP])
    assert not validate_dependencies(metadata, [])
    monkeypatch.delattr(wms_workspace, "WMS_WORKSPACE_API_VERSION")
    assert not validate_dependencies(metadata, [ERP, "host:wms-workspace"])


def test_installed_wms_runtime_requires_current_enterprise_entitlement(
    mod_accounts, signed_runtime_mod, monkeypatch
):
    manager = mod_manager.ModManager(str(signed_runtime_mod.root))
    monkeypatch.setattr(mod_manager, "get_mod_manager", lambda: manager)
    monkeypatch.setattr(ModRegistry, "_instance", ModRegistry())
    package, _, _ = signed_runtime_mod.build_package(mod_id=WMS, source=SOURCE)

    with mod_accounts.sessions.begin() as db:
        db.add(Role(name="warehouse-reader", permissions=[Permission(code="shipment.view", name="查看仓储")]))
        db.get(User, 1).role = "warehouse-reader"
        for uid in (1, 2):
            session = db.query(Session).filter_by(session_id=f"mod-session-{uid}").one()
            session.entitled_mod_ids_json = json.dumps([WMS])

    app = FastAPI()
    app.include_router(get_mods_router())
    runtime = f"/api/mods/runtime/{WMS}"
    try:
        with request_entitlement_scope():
            set_session_entitlements(
                market_user_id=101, market_username="SUNBIRD", entitled_client_mod_ids={WMS}
            )
            assert manager.load_mod(ERP)
            ok, message, _ = manager.install_mod_package(package, owner_scope="tenant:1")
            assert ok, message
            assert mod_manager._register_single_mod_http_routes(app, manager, WMS)

        # Exercise the callable selected by the signed manifest with a real session.
        @app.get("/test-delivery-observations")
        def delivery_probe(request: Request):
            return manager._backend_entry_modules[WMS].verify_delivery(request)

        with TestClient(app, headers={"X-Session-ID": "mod-session-1"}) as client:
            response = client.get(runtime)
            assert response.status_code == 200, response.text
            info = response.json()["data"]
            assert info["runtime_status"] == "running" and info["owner_scope"] == "tenant:1"
            assert [route["path"] for route in info["routes"]] == [f"/mod/{WMS}/workspace"]
            routes = client.get("/api/mods/routes").json()["data"]
            advertised = [row["runtime"] for row in routes if row["mod_id"] == WMS]
            assert advertised == [info]
            assert info["package_sha256"] == hashlib.sha256(Path(package).read_bytes()).hexdigest()
            asset = info["entry_url"]
            javascript = client.get(asset)
            assert javascript.status_code == 200
            assert javascript.content == (SOURCE / "frontend/runtime/index.js").read_bytes()
            assert client.get(asset.removesuffix(".js") + ".css").status_code == 200
            probe = client.get("/test-delivery-observations")
            assert probe.status_code == 200, probe.text
            assert probe.json() == {
                "passed": True,
                "observations": {"erp_movements_readable": True, "warehouse_work_orders_readable": True},
            }
            assert client.get(runtime, headers={"X-Session-ID": "mod-session-2"}).status_code == 403
            with mod_accounts.sessions.begin() as db:
                session = db.query(Session).filter_by(session_id="mod-session-1").one()
                session.entitled_mod_ids_json = "[]"
            assert client.get(runtime).status_code == 403
            assert all(row["mod_id"] != WMS for row in client.get("/api/mods/routes").json()["data"])
            assert client.get(asset).status_code == 403
            assert client.get("/test-delivery-observations").status_code == 403
    finally:
        manager.unload_mod(WMS)
        manager.unload_mod(ERP)
