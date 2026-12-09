"""Exercise TMS through signed installation, real sessions and mounted host routes."""

import json
from datetime import timedelta
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db import models
from app.db.db_base import Base
from app.db.models.permission import Permission, Role
from app.db.models.user import Session as LoginSession
from app.enterprise.mod_entitlements import request_entitlement_scope, set_session_entitlements
from app.fastapi_routes.mods_routes import get_mods_router
from app.infrastructure.mods import mod_manager
from app.infrastructure.mods.manifest import parse_manifest, validate_dependencies
from app.infrastructure.mods.package import ModPackage
from app.infrastructure.mods.registry import ModRegistry
from app.mod_sdk import owner_workspace
from app.mod_sdk.host_profile import get_protected_client_mod_ids
from app.mod_sdk.industry_baseline import (
    build_industry_baseline_plan,
    is_new_industry_choice_allowed,
)
from app.mod_sdk.industry_seed import open_industry_seed_mod_ids
from app.utils.time import utc_now_naive

MOD = "xcagi-tms"
SOURCE = Path(__file__).resolve().parents[1] / "mods" / "system" / MOD
API = f"/api/mod/{MOD}/waybills"
RUNTIME = f"/api/mods/runtime/{MOD}"
TENANT = 731


def test_tms_optional_host_contract(monkeypatch):
    metadata = parse_manifest(str(SOURCE))
    assert metadata and validate_dependencies(metadata, [])
    assert MOD in get_protected_client_mod_ids()
    assert MOD not in open_industry_seed_mod_ids()
    assert not is_new_industry_choice_allowed(MOD, None)
    assert MOD not in build_industry_baseline_plan("物流")["required_mod_ids"]
    monkeypatch.delattr(owner_workspace, "WORKSPACE_PERMISSIONS_API_VERSION")
    assert not validate_dependencies(metadata, ["host:workspace-permissions"])


@pytest.fixture
def tms_host(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("XCAGI_REQUIRE_SIGNED_MODS", "1")
    install_root = tmp_path / "mods"
    install_root.mkdir()
    manager = mod_manager.ModManager(str(install_root))
    monkeypatch.setattr(mod_manager, "get_mod_manager", lambda: manager)
    monkeypatch.setattr(ModRegistry, "_instance", ModRegistry())
    key = Ed25519PrivateKey.generate()
    key_path = tmp_path / "test-signing-key.pem"
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    monkeypatch.setattr(
        "app.infrastructure.mods.trusted_keys.load_trusted_public_keys", lambda: [key.public_key()]
    )
    package = ModPackage(str(SOURCE)).create_package(
        str(tmp_path / "packages"), include_signature=True, private_key=str(key_path)
    )
    engine = create_engine(f"sqlite:///{tmp_path / 'host.sqlite3'}")
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr("app.db.HostSessionLocal", factory)
    monkeypatch.setattr("app.db.session.SessionLocal", factory)
    Base.metadata.create_all(engine)
    with factory.begin() as db:
        view = Permission(name="查看运单", code="shipment.view")
        create = Permission(name="登记运单", code="shipment.create")
        edit = Permission(name="编辑运单", code="shipment.edit")
        db.add_all(
            [
                Role(name="dispatcher", permissions=[view, create, edit]),
                Role(name="observer", permissions=[view]),
                Role(name="registrar", permissions=[view, create]),
                Role(name="fleet-editor", permissions=[view, edit]),
            ]
        )
        for uid, name, role, tenant in (
            (101, "dispatcher", "dispatcher", TENANT),
            (102, "observer", "observer", TENANT),
            (103, "other-dispatcher", "dispatcher", TENANT + 1),
            (104, "registrar", "registrar", TENANT),
            (105, "fleet-editor", "fleet-editor", TENANT),
        ):
            db.add(
                models.User(id=uid, username=name, password="unused", role=role, tenant_id=tenant)
            )
            db.flush()
            db.add(
                LoginSession(
                    session_id=f"test-tms-{name}",
                    user_id=uid,
                    tenant_id=tenant,
                    market_user_id=84,
                    expires_at=utc_now_naive() + timedelta(hours=1),
                    entitled_mod_ids_json=json.dumps([MOD]),
                )
            )
    app = FastAPI()
    app.include_router(get_mods_router())

    def install():
        with request_entitlement_scope():
            set_session_entitlements(
                market_user_id=84, market_username="dispatcher", entitled_client_mod_ids={MOD}
            )
            ok, message, _ = manager.install_mod_package(package, owner_scope=f"tenant:{TENANT}")
            assert ok, message
            assert mod_manager._register_single_mod_http_routes(app, manager, MOD)

    try:
        with TestClient(app, headers={"X-Session-ID": "test-tms-dispatcher"}) as client:
            yield client, install, factory
    finally:
        manager.unload_mod(MOD)
        engine.dispose()


def test_tms_signed_delivery_and_entitlement(tms_host):
    client, install, factory = tms_host
    booking = {
        "waybill_no": "CD-025",
        "origin": "成都",
        "destination": "重庆",
        "cargo": "五金件",
        "source_ref": "OUT-15",
    }
    assert client.get(API).status_code == 404
    install()
    runtime = client.get(RUNTIME)
    assert runtime.status_code == 200, runtime.text
    metadata = runtime.json()["data"]
    assert metadata["routes"][0]["path"] == f"/mod/{MOD}/workspace"
    entry = metadata["entry_url"]
    for asset in (entry, entry.removesuffix(".js") + ".css"):
        response = client.get(asset)
        assert response.status_code == 200 and response.content

    registrar = {"X-Session-ID": "test-tms-registrar"}
    editor = {"X-Session-ID": "test-tms-fleet-editor"}
    assert client.get(API, headers=registrar).json()["can_edit"] is False
    assert client.get(API, headers=editor).json()["can_create"] is False
    assert client.post(API, headers=editor, json=booking).status_code == 403
    new = client.post(API, headers=registrar, json=booking)
    assert new.status_code == 201, new.text
    record = new.json()
    url = f"{API}/{record['id']}"
    reader = {"X-Session-ID": "test-tms-observer"}
    assert client.get(API, headers=reader).json()["can_edit"] is False
    assert client.post(API, headers=reader, json=booking).status_code == 403
    assert client.get(url, headers={"X-Session-ID": "test-tms-other-dispatcher"}).status_code == 403
    dispatch = {"action": "dispatch", "carrier": "西南物流", "vehicle": "川A12345"}
    assert (
        client.post(
            url + "/actions", headers=registrar, json={**dispatch, "expected_version": 1}
        ).status_code
        == 403
    )
    for action in [
        dispatch,
        {"action": "depart"},
        {"action": "exception", "note": "道路管制"},
        {"action": "resolve", "note": "已改道"},
        {"action": "sign", "recipient": "王师傅", "proof_ref": "POD-025"},
    ]:
        response = client.post(
            url + "/actions", headers=editor, json={**action, "expected_version": record["version"]}
        )
        assert response.status_code == 200, response.text
        record = response.json()

    with factory.begin() as db:
        db.query(LoginSession).filter_by(
            session_id="test-tms-dispatcher"
        ).one().entitled_mod_ids_json = "[]"
    for route in (url, RUNTIME, entry):
        assert client.get(route).status_code == 403
    with factory.begin() as db:
        db.query(LoginSession).filter_by(
            session_id="test-tms-dispatcher"
        ).one().entitled_mod_ids_json = json.dumps([MOD])
    removed = client.delete(f"/api/mods/{MOD}")
    assert removed.status_code == 200 and removed.json()["success"]
    assert client.get(url).status_code == 404
    install()
    assert client.get(url).json() == record
    assert (record["status"], record["proof_ref"]) == ("signed", "POD-025")
