"""Signed MES installation and production posting through its mounted enterprise routes."""

import json
from datetime import timedelta
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.db import models as m
from app.db.db_base import Base
from app.db.models.mrp import Bom, BomLine, ManufacturingOrder
from app.db.models.permission import MES_PERMISSIONS, Permission, Role
from app.db.models.user import Session as LoginSession
from app.enterprise.mod_entitlements import request_entitlement_scope, set_session_entitlements
from app.fastapi_routes.mods_routes import get_mods_router
from app.infrastructure.mods import mod_manager
from app.infrastructure.mods.package import ModPackage
from app.infrastructure.mods.registry import ModRegistry
from app.infrastructure.tenant_scope import owned_tenant_scope
from app.utils.time import utc_now_naive

ROOT = Path(__file__).resolve().parents[2]
MOD = "xcagi-mes"
API = f"/api/mod/{MOD}"


def seed_factory(factory, tenant, prefix):
    with owned_tenant_scope(tenant), factory.begin() as db:
        raw = m.Product(model_number=prefix + "-RAW", name="铝坯", unit="件")
        finished = m.Product(model_number=prefix + "-FG", name="支架", unit="件")
        warehouse = m.Warehouse(code=prefix, name=prefix + "车间", status="active")
        db.add_all([raw, finished, warehouse])
        db.flush()
        bom = Bom(
            code=prefix + "-BOM",
            product_id=finished.id,
            product_name=finished.name,
            lines=[BomLine(product_id=raw.id, product_name=raw.name, quantity=2, unit="件")],
        )
        db.add(bom)
        db.add(
            m.InventoryLedger(
                product_id=raw.id,
                warehouse_id=warehouse.id,
                quantity=10,
                available_quantity=10,
                reserved_quantity=0,
                unit="件",
            )
        )
        db.flush()
        return bom.id, warehouse.id, raw.id, finished.id


def test_signed_install_plan_issue_receive_replay_and_revocation(
    tmp_path, monkeypatch, isolated_business_engine
):
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    root = tmp_path / "mods"
    root.mkdir()
    manager = mod_manager.ModManager(str(root))
    monkeypatch.setattr(mod_manager, "get_mod_manager", lambda: manager)
    monkeypatch.setattr(ModRegistry, "_instance", ModRegistry())
    key = Ed25519PrivateKey.generate()
    signing_key = tmp_path / "sign.pem"
    signing_key.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    monkeypatch.setattr(
        "app.infrastructure.mods.trusted_keys.load_trusted_public_keys", lambda: [key.public_key()]
    )
    Base.metadata.create_all(isolated_business_engine)
    factory = sessionmaker(bind=isolated_business_engine, expire_on_commit=False)
    monkeypatch.setattr("app.db.HostSessionLocal", factory)
    monkeypatch.setattr("app.db.session.SessionLocal", factory)
    tenant = 837
    with factory.begin() as db:
        db.add_all([m.Tenant(id=tid, code=f"MES-{tid}", name="测试企业") for tid in (tenant, 838)])
    session_id = "mes-session"
    bom, wh, raw, fg = seed_factory(factory, tenant, "WH-A")
    other_bom, other_wh, _, _ = seed_factory(factory, 838, "WH-B")
    with factory.begin() as db:
        perms = [Permission(name=name, code=code) for code, name in MES_PERMISSIONS.items()]
        role = Role(name=f"tenant:{tenant}:production", permissions=perms)
        db.add(role)
        db.add(
            m.User(id=101, username="车间主管", password="unused", tenant_id=tenant, role=role.name)
        )
        db.flush()
        db.add(
            LoginSession(
                session_id=session_id,
                user_id=101,
                tenant_id=tenant,
                market_user_id=73,
                expires_at=utc_now_naive() + timedelta(hours=1),
                entitled_mod_ids_json=json.dumps([MOD]),
            )
        )
    app = FastAPI()
    app.include_router(get_mods_router())
    client = TestClient(app, headers={"X-Session-ID": session_id})
    payload = {"order_no": "MES-ACCEPT-001", "bom_id": bom, "warehouse_id": wh, "quantity": 3}

    def post(path, body=None):
        response = client.post(API + path, json=body)
        assert response.status_code == 200, response.text
        return response.json()["data"]

    try:
        assert client.get(API + "/orders").status_code == 404
        package = ModPackage(str(ROOT / "mods" / "system" / MOD)).create_package(
            str(tmp_path / "packages"), include_signature=True, private_key=str(signing_key)
        )
        with request_entitlement_scope():
            set_session_entitlements(
                market_user_id=73, market_username="车间主管", entitled_client_mod_ids={MOD}
            )
            ok, message, _ = manager.install_mod_package(package, owner_scope=f"tenant:{tenant}")
            assert ok, message
            assert mod_manager._register_single_mod_http_routes(app, manager, MOD)

        runtime = client.get(f"/api/mods/runtime/{MOD}")
        assert runtime.status_code == 200, runtime.text
        assert client.get(runtime.json()["data"]["entry_url"]).status_code == 200
        assert [r["id"] for r in client.get(API + "/boms").json()["data"]] == [bom]
        assert client.get(API + "/warehouses").json()["data"] == [{"id": wh, "name": "WH-A车间"}]
        assert (
            client.post(API + "/orders", json={**payload, "bom_id": other_bom}).status_code == 404
        )
        assert (
            client.post(API + "/orders", json={**payload, "warehouse_id": other_wh}).status_code
            == 409
        )
        assert client.post(API + "/orders", json={**payload, "quantity": True}).status_code == 422

        plan = post("/preview", {"bom_id": bom, "warehouse_id": wh, "quantity": 3})
        assert plan["all_materials_sufficient"] and plan["materials"][0]["required_quantity"] == 6
        oid = post("/orders", payload)["id"]
        assert post("/orders", payload)["id"] == oid
        assert client.post(API + "/orders", json={**payload, "quantity": 4}).status_code == 409
        order = f"/orders/{oid}"
        assert client.post(API + order + "/finish", json={"warehouse_id": wh}).status_code == 409
        assert post(order + "/confirm")["status"] == "confirmed"
        assert post(order + "/consume", {"warehouse_id": wh})["status"] == "in_progress"
        assert post(order + "/consume", {"warehouse_id": wh})["status"] == "in_progress"
        report = {
            "request_id": "press-day",
            "operation": "冲压",
            "work_center": "冲床01",
            "shift": "白班",
            "good_quantity": 2,
        }
        first = post(order + "/reports", report)
        assert post(order + "/reports", report)["id"] == first["id"]
        assert client.post(API + order + "/finish", json={"warehouse_id": wh}).status_code == 409
        post(
            order + "/reports",
            {**report, "request_id": "press-night", "shift": "夜班", "good_quantity": 1},
        )
        rows = client.get(API + order + "/reports").json()["data"]
        assert [(r["shift"], r["good_quantity"], r["operator"]) for r in rows] == [
            ("夜班", 1, "车间主管"),
            ("白班", 2, "车间主管"),
        ]
        assert post(order + "/finish", {"warehouse_id": wh})["status"] == "done"
        assert post(order + "/finish", {"warehouse_id": wh})["status"] == "done"

        result = client.get(API + order).json()["data"]
        assert result["lines"][0]["consumed_quantity"] == 6
        assert sorted(
            (r["product_id"], r["quantity"], r["operator"]) for r in result["movements"]
        ) == [(raw, -6, "车间主管"), (fg, 3, "车间主管")]
        assert client.get(API + "/orders?status=done").json()["total"] == 1
        with owned_tenant_scope(tenant), factory() as db:
            assert db.query(ManufacturingOrder).count() == 1
            assert {r.product_id: r.available_quantity for r in db.query(m.InventoryLedger)} == {
                raw: 4,
                fg: 3,
            }

        with factory.begin() as db:
            role = db.query(Role).filter_by(name=f"tenant:{tenant}:production").one()
            role.permissions = [p for p in role.permissions if p.code == "mes.view"]
        assert client.post(API + "/orders", json=payload).status_code == 403
        assert "create_order" not in client.get(API + "/orders").json()["permissions"]
        with factory.begin() as db:
            db.query(LoginSession).filter_by(
                session_id=session_id
            ).one().entitled_mod_ids_json = "[]"
        assert client.get(API + order).status_code == 403
        assert client.get(f"/api/mods/runtime/{MOD}").status_code == 403
    finally:
        client.close()
        manager.unload_mod(MOD)
