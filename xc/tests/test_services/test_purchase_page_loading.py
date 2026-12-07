from contextlib import contextmanager
from datetime import date, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from app.db.db_base import Base
from app.db.models import (
    PurchaseInbound,
    PurchaseInboundItem,
    PurchaseOrder,
    PurchaseOrderItem,
    Supplier,
    Warehouse,
)
from app.db.tenant_filter import install_tenant_filter
from app.domain.context.current_request import owned_tenant_scope
from app.domain.shared_services import purchase_service
from app.fastapi_routes import purchase


@pytest.fixture
def purchase_pages(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'purchase.db'}")
    install_tenant_filter()
    Base.metadata.create_all(engine)
    # Some historical imports predate referential checks. Only the isolated seed
    # connection may write a dangling reference; the request sessions retain normal settings.
    with engine.begin() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        connection.execute(
            Supplier.__table__.insert(),
            [
                {"id": i, "tenant_id": 8 if i == 201 else 7, "code": str(i), "name": f"S{i}"}
                for i in range(1, 202)
            ],
        )
        connection.execute(
            Warehouse.__table__.insert(),
            [
                {"id": i, "tenant_id": 8 if i == 11 else 7, "code": str(i), "name": f"W{i}"}
                for i in range(1, 12)
            ],
        )
        for model, items, number, day, parent in (
            (PurchaseOrder, PurchaseOrderItem, "order_no", "order_date", "order_id"),
            (PurchaseInbound, PurchaseInboundItem, "inbound_no", "inbound_date", "inbound_id"),
        ):
            rows, lines = [], []
            for i in range(1, 204):
                # 201 references another tenant, 202 has a missing relationship,
                # and 203 is a valid document owned by the other tenant.
                tenant = 8 if i == 203 else 7
                supplier = 201 if i == 203 else i
                warehouse = 11 if i in (201, 203) else 12 if i == 202 else (i % 10) + 1
                row = {
                    "id": i,
                    "tenant_id": tenant,
                    number: str(i),
                    day: date(2026, 1, 1 if i <= 200 else 2),
                    "supplier_id": supplier,
                    "warehouse_id": warehouse,
                    "total_amount": 12.34,
                    "created_at": datetime(2026, 1, 1) + timedelta(minutes=i),
                }
                if model is PurchaseInbound:
                    row["order_id"] = i
                rows.append(row)
                for n in (1, 2):
                    lines.append({"tenant_id": tenant, parent: i, "product_id": n, "quantity": n})
            # The original scoped relationship must hide this corrupt foreign-tenant detail.
            lines.append({"tenant_id": 8, parent: 200, "product_id": 99, "quantity": 99})
            connection.execute(model.__table__.insert(), rows)
            connection.execute(items.__table__.insert(), lines)

    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=ON")

    @contextmanager
    def sessions():
        with Session(engine) as session:
            yield session

    monkeypatch.setattr(purchase_service, "get_db", sessions)
    statements = []

    @event.listens_for(engine, "before_cursor_execute")
    def count_selects(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    app = FastAPI()
    app.include_router(purchase.router)
    try:
        with TestClient(app) as client:
            yield client, statements
    finally:
        engine.dispose()


@pytest.mark.parametrize("resource", ["orders", "inbounds"])
def test_purchase_page_reads_scoped_details_in_three_selects(purchase_pages, resource):
    client, statements = purchase_pages
    url = f"/api/purchase/{resource}"
    with owned_tenant_scope(7):
        for size in (20, 200):
            statements.clear()
            response = client.get(url, params={"end_date": "2026-01-01", "per_page": size})
            assert response.status_code == 200
            page = response.json()
            assert len(statements) == 3
            assert (page["success"], page["page"], page["per_page"], page["total"]) == (
                True,
                1,
                size,
                200,
            )
            assert [row["id"] for row in page["data"]] == list(range(200, 200 - size, -1))
            for row in page["data"]:
                assert row["supplier_name"] == f"S{row['id']}"
                assert row["total_amount"] == 12.34
                if resource == "inbounds":
                    assert row["warehouse_name"] == f"W{row['warehouse_id']}"
                assert sorted(item["product_id"] for item in row["items"]) == [1, 2]
        params = {"start_date": "2026-01-02"}
        historical = client.get(url, params=params).json()
        if resource == "orders":
            assert historical["total"] == 0 and historical["data"] == []
        else:
            assert historical["total"] == 2
            assert [
                (row["id"], row["supplier_name"], row["warehouse_name"])
                for row in historical["data"]
            ] == [
                (202, None, None),
                (201, None, None),
            ]
        filters = (
            {"supplier_id": 2, "status": "draft"}
            if resource == "orders"
            else {"supplier_id": 2, "order_id": 2}
        )
        filtered = client.get(url, params=filters).json()
        assert filtered["total"] == 1 and [row["id"] for row in filtered["data"]] == [2]
        assert client.get(url, params={**filters, "page": 2}).json()["data"] == []
    with owned_tenant_scope(8):
        other = client.get(url).json()
        assert other["total"] == 1 and [row["id"] for row in other["data"]] == [203]
