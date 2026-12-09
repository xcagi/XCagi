"""Exercise QMS through signed installation, tenant RBAC and the desktop runtime."""

import json
import logging
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.bootstrap.seeding import seed_rbac
from app.db.db_base import Base
from app.db.models.permission import Permission, Role
from app.db.models.user import Session as LoginSession
from app.db.models.user import User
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
from scripts.dev.mods_ssot import SOURCE_ONLY_MODS

MID = "xcagi-qms"
SOURCE = Path(__file__).resolve().parents[1] / "mods" / "system" / MID
API = f"/api/mod/{MID}/inspections"


def test_qms_requires_host_permissions_and_an_explicit_install(monkeypatch):
    manifest = parse_manifest(str(SOURCE))
    assert manifest and validate_dependencies(manifest, [])
    monkeypatch.delattr(owner_workspace, "WORKSPACE_PERMISSIONS_API_VERSION")
    assert not validate_dependencies(manifest, [])
    assert MID in SOURCE_ONLY_MODS and MID in get_protected_client_mod_ids()
    assert MID not in open_industry_seed_mod_ids()
    assert not is_new_industry_choice_allowed(MID, None)
    assert MID not in build_industry_baseline_plan("通用")["required_mod_ids"]


def test_qms_signed_install_scoped_roles_revoke_and_reinstall(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    mods = tmp_path / "mods"
    mods.mkdir()
    manager = mod_manager.ModManager(str(mods))
    monkeypatch.setattr(mod_manager, "get_mod_manager", lambda: manager)
    monkeypatch.setattr(ModRegistry, "_instance", ModRegistry())
    key = Ed25519PrivateKey.generate()
    key_file = tmp_path / "sign.pem"
    key_file.write_bytes(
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
        str(tmp_path / "packages"), include_signature=True, private_key=str(key_file)
    )
    engine = create_engine(f"sqlite:///{tmp_path / 'host.sqlite'}")
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr("app.db.HostSessionLocal", factory)
    monkeypatch.setattr("app.db.session.SessionLocal", factory)
    Base.metadata.create_all(engine)
    seed_rbac(engine, logger=logging.getLogger(__name__))
    with factory.begin() as db:
        view = db.query(Permission).filter_by(code="qms.view").one()
        edit = db.query(Permission).filter_by(code="qms.edit").one()
        for account, tenant, permissions in [
            (1, 17, [view, edit]),
            (2, 17, [view]),
            (3, 29, [view, edit]),
        ]:
            role = Role(name=f"tenant:{tenant}:quality-{account}", permissions=permissions)
            db.add_all(
                [
                    role,
                    User(
                        id=account,
                        username=f"qa-{account}",
                        role=role.name,
                        password="unused",
                        tenant_id=tenant,
                    ),
                ]
            )
            db.flush()
            db.add(
                LoginSession(
                    user_id=account,
                    tenant_id=tenant,
                    session_id=f"qms-{account}",
                    market_user_id=account,
                    expires_at=utc_now_naive() + timedelta(hours=1),
                    entitled_mod_ids_json=json.dumps([MID]),
                )
            )
    app = FastAPI()
    app.include_router(get_mods_router())

    def install():
        with request_entitlement_scope():
            set_session_entitlements(
                market_user_id=1, market_username="qa-1", entitled_client_mod_ids={MID}
            )
            ok, message, _ = manager.install_mod_package(package, owner_scope="tenant:17")
            assert ok, message
            assert mod_manager._register_single_mod_http_routes(app, manager, MID)

    def grant(ids):
        with factory.begin() as db:
            db.query(LoginSession).filter_by(user_id=1).one().entitled_mod_ids_json = json.dumps(
                ids
            )

    plan = {
        "request_id": str(uuid4()),
        "stage": "incoming",
        "product": "外壳",
        "batch_no": "A-78",
        "lot_size": 24,
        "sample_size": 3,
        "accept_limit": 0,
        "standard": "无裂纹",
    }
    try:
        with TestClient(app, headers={"X-Session-ID": "qms-1"}) as client:
            assert client.get(API).status_code == 404
            install()
            runtime = client.get(f"/api/mods/runtime/{MID}")
            assert runtime.status_code == 200, runtime.text
            metadata = runtime.json()["data"]
            assert metadata["routes"][0]["path"] == f"/mod/{MID}/inspections"
            entry = metadata["entry_url"]
            assert client.get(entry).status_code == 200
            record = client.post(API, json=plan)
            assert record.status_code == 201, record.text
            detail = f"{API}/{record.json()['id']}"
            viewer = {"X-Session-ID": "qms-2"}
            foreign = {"X-Session-ID": "qms-3"}
            assert client.get(detail, headers=viewer).status_code == 200
            assert client.get(API, headers=viewer).json()["can_edit"] is False
            assert client.post(API, headers=viewer, json=plan).status_code == 403
            assert client.get(detail, headers=foreign).status_code == 403
            grant([])
            for path in (API, detail, entry):
                assert client.get(path).status_code == 403
            assert client.post(API, json=plan).status_code == 403
            grant([MID])
            removed = client.delete(f"/api/mods/{MID}")
            assert removed.status_code == 200 and removed.json()["success"], removed.text
            assert client.get(detail).status_code == 404
            install()
            assert client.get(detail).json()["batch_no"] == plan["batch_no"]
    finally:
        manager.unload_mod(MID)
        engine.dispose()
