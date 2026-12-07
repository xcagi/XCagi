"""Exercise the inventory reports through their HTTP routes using real tenant-filtered SQL."""

from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateTable

from app.db.db_base import Base
from app.db.models import InventoryLedger, InventoryTransaction, Product, Warehouse
from app.domain.shared_services import report_service
from app.fastapi_routes.reports import router
from app.infrastructure.tenant_scope import tenant_scope
from app.middleware.industry_context import IndustryContextMiddleware
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor

ROUTE = "/api/report/inventory/transactions"
START = datetime(2026, 1, 1, 9)


def movement(row_id, product, warehouse, *, tenant=7, kind="in"):
    return {
        "id": row_id,
        "product_id": product,
        "warehouse_id": warehouse,
        "tenant_id": tenant,
        "transaction_type": kind,
        "transaction_date": START + timedelta(minutes=row_id),
        "quantity": 2.5,
        "before_quantity": 1,
        "after_quantity": 3.5,
        "unit_price": 1.25,
        "total_amount": 3.13,
        "reference_type": "stocktake",
        "operator": "tester",
        "remark": "counted",
    }


@pytest.fixture
def report_http(isolated_business_engine, trusted_actor, monkeypatch):
    engine = isolated_business_engine
    actors = {tenant: trusted_actor(tenant_id=tenant) for tenant in (7, 8)}
    monkeypatch.setattr(report_service, "get_db", sessionmaker(bind=engine).begin)
    app = FastAPI()
    app.add_middleware(IndustryContextMiddleware)
    app.include_router(router)
    selects = []

    @event.listens_for(engine, "before_cursor_execute")
    def record_select(conn, cursor, statement, *args):
        if statement.lstrip().upper().startswith("SELECT") and any(
            table in statement for table in ("inventory_transactions", "products", "warehouses")
        ):
            selects.append(statement)

    with TestClient(app) as client:

        def request_report(tenant=7, *, path=ROUTE, **params):
            selects.clear()
            headers = actors[tenant].headers if tenant else {}
            with tenant_scope(None):
                response = client.get(path, params=params, headers=headers)
            assert response.status_code == 200
            assert len(selects) == 1
            return response.json()

        yield engine, request_report


def test_filters_and_cross_tenant_relationships(report_http):
    engine, report = report_http
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(
            Product.__table__.insert(),
            [
                {"id": n, "name": f"product-{n}", "tenant_id": tenant}
                for n, tenant in ((1, 7), (2, 7), (3, 8))
            ],
        )
        conn.execute(
            Warehouse.__table__.insert(),
            [
                {"id": n, "code": str(n), "name": f"warehouse-{n}", "tenant_id": tenant}
                for n, tenant in ((1, 7), (2, 7), (3, 8))
            ],
        )
        conn.execute(
            InventoryTransaction.__table__.insert(),
            [
                movement(1, 1, 1),
                movement(2, 1, 1),
                movement(3, 2, 2, kind="out"),
                movement(4, 3, 1),
                movement(5, 1, 3),
                movement(6, 3, 3, tenant=8),
            ],
        )

    all_rows = report()
    assert all_rows["success"] and all_rows["count"] == 5
    assert [(r["id"], r["product_name"], r["warehouse_name"]) for r in all_rows["data"]] == [
        (5, "product-1", None),
        (4, None, "warehouse-1"),
        (3, "product-2", "warehouse-2"),
        (2, "product-1", "warehouse-1"),
        (1, "product-1", "warehouse-1"),
    ]
    timestamp = (START + timedelta(minutes=2)).isoformat()
    assert report(
        start_date=timestamp, end_date=timestamp, transaction_type="in", product_id=1
    ) == {
        "success": True,
        "count": 1,
        "data": [
            {
                "id": 2,
                "transaction_type": "in",
                "product_name": "product-1",
                "warehouse_name": "warehouse-1",
                "quantity": 2.5,
                "before_quantity": 1.0,
                "after_quantity": 3.5,
                "unit_price": 1.25,
                "total_amount": 3.13,
                "reference_type": "stocktake",
                "transaction_date": timestamp,
                "operator": "tester",
                "remark": "counted",
            }
        ],
    }
    assert report(product_id=1, transaction_type="out") == {"success": True, "count": 0, "data": []}
    assert [r["id"] for r in report(tenant=8)["data"]] == [6]
    assert report(tenant=None) == {"success": True, "count": 0, "data": []}


def test_historical_dangling_references_still_return_transaction(report_http):
    engine, report = report_http
    # Only this synthetic history table predates its foreign keys. Both DBs exercise
    # the current mapper and tenant hook against a genuine missing product and warehouse.
    with engine.begin() as conn:
        conn.execute(
            CreateTable(InventoryTransaction.__table__, include_foreign_key_constraints=[])
        )
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(InventoryTransaction.__table__.insert(), [movement(1, 404, 405)])
    data = report()
    assert data["count"] == 1
    row = data["data"][0]
    assert (row["id"], row["product_name"], row["warehouse_name"]) == (1, None, None)


def test_limit_and_round_trips_at_100_and_1000_distinct_products(report_http):
    engine, report = report_http
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(
            Product.__table__.insert(),
            [{"id": i, "name": f"product-{i}", "tenant_id": 7} for i in range(1, 1002)],
        )
        conn.execute(
            Warehouse.__table__.insert(),
            [
                {"id": i, "code": str(i), "name": f"warehouse-{i}", "tenant_id": 7}
                for i in range(1, 11)
            ],
        )
        conn.execute(
            InventoryTransaction.__table__.insert(),
            [movement(i, i, (i - 1) % 10 + 1) for i in range(1, 1002)],
        )
    for size, params, newest in (
        (100, {"end_date": (START + timedelta(minutes=100)).isoformat()}, 100),
        (1000, {}, 1001),
    ):
        response = report(**params)
        assert response["count"] == size
        assert [(r["id"], r["product_name"], r["warehouse_name"]) for r in response["data"]] == [
            (i, f"product-{i}", f"warehouse-{(i - 1) % 10 + 1}")
            for i in range(newest, newest - size, -1)
        ]


def test_balance_report_loads_only_visible_warehouse_names_in_one_query(report_http):
    engine, request = report_http
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(
            Product.__table__.insert(),
            [
                {
                    "id": n,
                    "name": f"p{n}",
                    "model_number": f"M{n}",
                    "category": category,
                    "tenant_id": tenant,
                }
                for n, category, tenant in [(1, "A", 7), (2, "A", 7), (3, "B", 7), (4, "B", 8)]
            ],
        )
        conn.execute(
            Warehouse.__table__.insert(),
            [
                {"id": n, "code": str(n), "name": f"w{n}", "tenant_id": tenant}
                for n, tenant in [(1, 7), (2, 7), (3, 8)]
            ],
        )
        conn.execute(
            InventoryLedger.__table__.insert(),
            [
                {
                    "id": n,
                    "product_id": product,
                    "warehouse_id": warehouse,
                    "batch_no": str(n),
                    "quantity": 2,
                    "available_quantity": 1.5,
                    "reserved_quantity": 0.5,
                    "tenant_id": tenant,
                }
                for n, product, warehouse, tenant in [
                    (1, 1, 1, 7),
                    (2, 1, 1, 7),
                    (3, 1, 2, 7),
                    (4, 2, 2, 7),
                    (5, 3, 3, 7),
                    (6, 4, 1, 7),
                    (7, 4, 3, 8),
                ]
            ],
        )

    def balances(tenant=7, **params):
        return request(tenant, path="/api/report/inventory", **params)

    result = balances()
    assert result["summary"] == {"total_products": 3, "total_quantity": 10, "total_available": 7.5}
    rows = {row["product_id"]: row for row in result["data"]}
    assert set(rows) == {1, 2, 3}
    assert rows[1]["warehouse_name"] in {"w1", "w2"}  # Existing first-batch display rule.
    assert (
        rows[1]["total_quantity"],
        rows[1]["available_quantity"],
        rows[1]["reserved_quantity"],
    ) == (6, 4.5, 1.5)
    assert rows[2]["warehouse_name"] == "w2" and rows[3]["warehouse_name"] is None
    assert balances(category="B")["data"] == [rows[3]]
    assert balances(warehouse_id=2)["summary"]["total_quantity"] == 4
    assert balances(warehouse_id=3)["data"] == [rows[3]]
    assert balances(tenant=8)["data"][0]["warehouse_name"] == "w3"
    assert balances(tenant=None)["data"] == []
    assert balances(category="unknown")["data"] == []
    with tenant_scope(7):
        by_model = report_service.ReportService().get_inventory_report(model_number="M2")
        assert by_model["data"] == [rows[2]]
