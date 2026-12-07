"""Check bounded SQL and tenant visibility at the normal inventory list route."""

from datetime import datetime

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import sessionmaker

from app.db.db_base import Base
from app.db.models import InventoryLedger, Product, StorageLocation, Warehouse
from app.domain.shared_services import inventory_service
from app.fastapi_routes.inventory import router
from app.infrastructure.tenant_scope import tenant_scope
from app.middleware.industry_context import IndustryContextMiddleware
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


def test_inventory_pages_keep_scoped_names_and_constant_reads(
    isolated_business_engine, trusted_actor, monkeypatch
):
    engine = isolated_business_engine
    Base.metadata.create_all(engine)
    actors = {tid: trusted_actor(tenant_id=tid) for tid in (7, 8)}
    monkeypatch.setattr(inventory_service, "get_db", sessionmaker(bind=engine).begin)
    app = FastAPI()
    app.add_middleware(IndustryContextMiddleware)
    app.include_router(router)

    own_ids = range(1, 1001)
    foreign = 2001
    stamp = datetime(2026, 1, 2, 9)
    with engine.begin() as db:
        db.execute(
            Product.__table__.insert(),
            [
                {
                    "id": n,
                    "tenant_id": 7 if n != foreign else 8,
                    "name": f"item {n}",
                    "model_number": f"M-{n}",
                }
                for n in [*own_ids, foreign]
            ],
        )
        db.execute(
            Warehouse.__table__.insert(),
            [
                {"id": n, "tenant_id": tid, "code": f"W{n}", "name": f"warehouse {n}"}
                for n, tid in ((1, 7), (2, 7), (foreign, 8))
            ],
        )
        db.execute(
            StorageLocation.__table__.insert(),
            [
                {
                    "id": n,
                    "tenant_id": 7 if n != foreign else 8,
                    "code": f"L{n}",
                    "name": f"bin {n}",
                    "warehouse_id": foreign if n == foreign else 1 + n % 2,
                }
                for n in [*own_ids, foreign]
            ],
        )
        db.execute(
            InventoryLedger.__table__.insert(),
            [
                {
                    "id": n,
                    "tenant_id": 8 if n == foreign else 7,
                    "product_id": foreign if n in (1001, foreign) else (1 if n == 2 else n),
                    "warehouse_id": foreign if n in (1000, foreign) else 1 + n % 2,
                    "location_id": foreign
                    if n in (1000, foreign)
                    else (n if n <= 1000 and n % 3 else None),
                    "batch_no": f"batch-{n}",
                    "quantity": n,
                    "created_at": stamp,
                }
                for n in [*own_ids, 1001, foreign]
            ],
        )

    selects = []

    @event.listens_for(engine, "before_cursor_execute")
    def capture(_conn, _cursor, statement, *_):
        if statement.lstrip().upper().startswith("SELECT"):
            selects.append(statement)

    try:
        with TestClient(app) as client:

            def fetch(tid=7, **params):
                selects.clear()
                with tenant_scope(None):
                    response = client.get(
                        "/api/inventory", headers=actors[tid].headers, params=params
                    )
                assert response.status_code == 200, response.text
                assert len(selects) == 2
                return response.json()

            first = fetch()
            assert first["success"] and (first["total"], first["page"], first["per_page"]) == (
                1000,
                1,
                50,
            )
            assert [row["id"] for row in first["data"]] == list(range(1000, 950, -1))
            full = fetch(per_page=1000)
            assert first["data"] == full["data"][:50]
            assert [row["id"] for row in full["data"]] == list(reversed(own_ids))
            for row in full["data"]:
                n = row["id"]
                product = 1 if n == 2 else n
                assert (
                    row["product_name"] == f"item {product}"
                    and row["product_code"] == f"M-{product}"
                )
                assert row["warehouse_name"] == (None if n == 1000 else f"warehouse {1 + n % 2}")
                assert row["location_name"] == (f"bin {n}" if n != 1000 and n % 3 else None)
                assert row["quantity"] == n and row["batch_no"] == f"batch-{n}"
            assert fetch(page=2)["data"] == full["data"][50:100]
            assert fetch(page=21)["data"] == []
            assert fetch(product_id=1)["data"] == full["data"][-2:]
            assert fetch(warehouse_id=2, keyword="m-7", batch_no="batch-7")["data"] == [
                full["data"][-7]
            ]
            assert fetch(product_id=foreign)["total"] == 0
            assert [row["id"] for row in fetch(tid=8)["data"]] == [foreign]
    finally:
        event.remove(engine, "before_cursor_execute", capture)
