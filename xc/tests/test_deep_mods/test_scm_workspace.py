"""SCM must plan against the same quantities, order lines and tenant as ERP."""

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db import models as m
from app.db.models.user import Session as LoginSession
from app.infrastructure.mods.install_receipts import mark_runtime_loaded
from app.mod_sdk.mods_bus import import_mod_backend_py
from app.infrastructure.tenant_scope import owned_tenant_scope
from app.mod_sdk import scm_workspace as scm

TODAY = date(2026, 12, 9)


def product(db, code, **values):
    fields = dict(name=code, model_number=code, min_stock=10, max_stock=20, unit="件")
    row = m.Product(**(fields | values))
    db.add(row)
    db.flush()
    return row.id


def stock(db, product_id, code, available, *, unit="件"):
    wh = m.Warehouse(name=code, code=code)
    db.add(wh)
    db.flush()
    db.add(m.InventoryLedger(
        product_id=product_id, warehouse_id=wh.id, quantity=Decimal(available) + 1,
        available_quantity=available, reserved_quantity=1, unit=unit,
    ))


def order(db, supplier_id, product_id, code, status, quantity, received, *, unit="件", due=TODAY):
    po = m.PurchaseOrder(order_no=code, supplier_id=supplier_id, order_date=date(2026, 12, 1),
                         status=status, delivery_date=due)
    db.add(po)
    db.flush()
    line = m.PurchaseOrderItem(order_id=po.id, product_id=product_id, quantity=quantity,
                               received_quantity=received, unit=unit)
    db.add(line)
    db.flush()
    return line.id


def supplier(db, code):
    row = m.Supplier(code=code, name=code)
    db.add(row)
    db.flush()
    return row.id


def test_net_requirement_uses_available_stock_and_each_live_order_once(mod_accounts):
    with owned_tenant_scope(1), mod_accounts.sessions.begin() as db:
        item = product(db, "A")
        stock(db, item, "WH-1", "2.1250")
        stock(db, item, "WH-2", "3.3750")
        sid = supplier(db, "owner-1")
        active = order(db, sid, item, "partial", "partial", "7.2500", "2.1250",
                       due=date(2026, 12, 8))
        order(db, sid, item, "due-today", "approved", "2.3750", "0")
        order(db, sid, item, "received", "partial", 3, 3)
        for state in ("draft", "completed", "cancelled"):
            order(db, sid, item, state, state, 100, 0)
    with owned_tenant_scope(2), mod_accounts.sessions.begin() as db:
        product(db, "Another company")
    with owned_tenant_scope(1), mod_accounts.sessions.begin() as db:
        plan = scm.supply_plan(db, 1, today=TODAY)
        assert plan["total"] == 1
        row, = plan["data"]
        assert row["product_id"] == item
        for key, expected in (
            ("current_quantity", "5.5"), ("suggest_quantity", "14.5"),
            ("open_quantity", "7.5"), ("overdue_quantity", "5.125"), ("net_quantity", "7"),
        ):
            assert Decimal(str(row[key])) == Decimal(expected), key
        # ERP subsequently receives more of the first delivery. A fresh read sees its remainder.
        db.get(m.PurchaseOrderItem, active).received_quantity = Decimal("3.125")
        db.flush()
        refreshed, = scm.supply_plan(db, 1, today=TODAY)["data"]
        assert Decimal(str(refreshed["net_quantity"])) == 8
        assert Decimal(str(refreshed["overdue_quantity"])) == Decimal("4.125")


def test_incompatible_outstanding_unit_withholds_net_decision(mod_accounts):
    with owned_tenant_scope(1), mod_accounts.sessions.begin() as db:
        item = product(db, "Unit mismatch")
        sid = supplier(db, "mixed-units")
        order(db, sid, item, "case", "approved", 1, 0, unit="箱")
        order(db, sid, item, "closed-case", "partial", 2, 2, unit="箱")
        order(db, sid, item, "each", "approved", 3, 0)
        row, = scm.supply_plan(db, 1, today=TODAY)["data"]
        assert row["unmatched_unit_lines"] == 1
        assert row["net_quantity"] is None
        assert Decimal(str(row["open_quantity"])) == 3


def test_mismatched_stock_is_not_added_to_the_sku_unit(mod_accounts):
    with owned_tenant_scope(1), mod_accounts.sessions.begin() as db:
        item = product(db, "Mixed warehouse units")
        stock(db, item, "WH-each", "2")
        stock(db, item, "WH-case", "100", unit="箱")
        db.flush()
        row, = scm.supply_plan(db, 1, today=TODAY)["data"]
        assert row["unmatched_unit_lines"] == 1
        assert row["net_quantity"] is None
        assert Decimal(str(row["current_quantity"])) == 2


def test_pages_count_only_low_active_products_and_never_reorder_covered_stock(mod_accounts):
    with owned_tenant_scope(1), mod_accounts.sessions.begin() as db:
        first = product(db, "First")
        second = product(db, "Second")
        balanced = product(db, "At threshold")
        stock(db, balanced, "WH-B", "10")
        product(db, "Disabled", is_active=0)
        product(db, "No reorder point", min_stock=0)
        sid = supplier(db, "covered")
        order(db, sid, first, "already-covered", "approved", 30, 0, due=None)
        db.flush()
        pages = [scm.supply_plan(db, 1, page=n, per_page=1, today=TODAY) for n in (1, 2, 3)]
        assert [page["total"] for page in pages] == [2, 2, 2]
        assert [len(page["data"]) for page in pages] == [1, 1, 0]
        rows = {row["product_id"]: row for page in pages for row in page["data"]}
        assert set(rows) == {first, second}
        assert Decimal(str(rows[first]["net_quantity"])) == 0
        assert Decimal(str(rows[first]["overdue_quantity"])) == 0
        assert Decimal(str(rows[second]["net_quantity"])) == 20


def test_signed_routes_read_original_po_and_honor_account_and_role_revocation(
    mod_accounts, signed_runtime_mod, monkeypatch,
):
    mod = "xcagi-scm"
    monkeypatch.setenv("XCAGI_OWNED_SOURCE_PROFILE", "guarded-host-v1")
    with mod_accounts.sessions.begin() as db:
        role = m.Role(name="scm-reader", permissions=[
            m.Permission(name="SCM plan", code="scm.plan.view"),
        ])
        db.add(role)
        for uid in (1, 2):
            db.get(m.User, uid).role = role.name
            db.query(LoginSession).filter_by(
                session_id=f"mod-session-{uid}"
            ).one().entitled_mod_ids_json = json.dumps([mod])
    with owned_tenant_scope(1), mod_accounts.sessions.begin() as db:
        item = product(db, "Under order")
        src = order(db, supplier(db, "Original supplier"), item, "original-PO", "partial", 5, 2)
    package = Path(__file__).resolve().parents[2] / "mods" / "system" / mod
    installed = signed_runtime_mod.install(mod_id=mod, source=package, owner="")
    mark_runtime_loaded(mod, mods_root=str(signed_runtime_mod.root), api_registered=True)
    entry = import_mod_backend_py(str(installed), mod, "blueprints")
    app = FastAPI()
    entry.register_fastapi_routes(app, mod)
    plan = f"/api/mod/{mod}/plan"
    details = f"/api/mod/{mod}/products/{item}/open-orders"
    with TestClient(app) as client:
        assert client.get(plan).status_code in (401, 403)
        client.cookies.set("session_id", "mod-session-1")
        result = client.get(plan)
        assert result.status_code == 200, result.text
        row, = result.json()["data"]
        assert row["product_id"] == item
        response = client.get(details)
        assert response.status_code == 200, response.text
        line, = response.json()["data"]
        assert (line["line_id"], line["order_no"], line["supplier_name"]) == (
            src, "original-PO", "Original supplier",
        )
        assert Decimal(str(line["open_quantity"])) == 3
        assert client.get(plan, params={"page": 0}).status_code == 422
        client.cookies.set("session_id", "mod-session-2")
        assert client.get(plan).json()["total"] == 0
        assert client.get(details).json() == client.get(
            f"/api/mod/{mod}/products/99999/open-orders"
        ).json()
        assert client.get(details).json()["data"] == []
        client.cookies.set("session_id", "mod-session-1")
        with mod_accounts.sessions.begin() as db:
            db.query(LoginSession).filter_by(session_id="mod-session-1").one().entitled_mod_ids_json = "[]"
        assert client.get(plan).status_code == 403
        assert client.get(details).status_code == 403
        with mod_accounts.sessions.begin() as db:
            db.query(LoginSession).filter_by(
                session_id="mod-session-1"
            ).one().entitled_mod_ids_json = json.dumps([mod])
            db.query(m.Role).filter_by(name="scm-reader").one().permissions = []
        assert client.get(plan).status_code == 403
