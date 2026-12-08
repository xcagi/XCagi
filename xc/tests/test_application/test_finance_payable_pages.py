from contextlib import contextmanager
from datetime import date, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, null
from sqlalchemy.orm import Session

from app.application import finance_app_service
from app.db.db_base import Base
from app.db.models import PurchaseOrder, Supplier
from app.db.tenant_filter import install_tenant_filter
from app.domain.context.current_request import owned_tenant_scope
from app.fastapi_routes import finance
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


@pytest.fixture
def payable_pages(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'finance.db'}")
    install_tenant_filter()
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        # Seed one orphan left by a historical import. Normal request connections use normal constraints.
        conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
        conn.execute(
            Supplier.__table__.insert(),
            [
                {"id": i, "tenant_id": 8 if i == 201 else 7, "code": str(i), "name": f"S{i}"}
                for i in range(1, 202)
            ],
        )
        extra_supplier_ids = {201: 201, 202: 999, 203: 1, 204: 201, 205: 1}
        conn.execute(
            PurchaseOrder.__table__.insert(),
            [
                {
                    "id": i,
                    "tenant_id": 8 if i == 204 else 7,
                    "supplier_id": extra_supplier_ids.get(i, i),
                    "order_no": str(i),
                    "order_date": date(2026, 1, 1) + timedelta(days=i),
                    "total_amount": 12.34,
                    "paid_amount": 2.04,
                    "status": "cancelled" if i == 205 else "draft",
                }
                for i in range(1, 206)
            ],
        )
    with engine.connect() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")

    @contextmanager
    def sessions():
        with Session(engine) as session:
            yield session

    monkeypatch.setattr(finance_app_service, "get_db", sessions)
    statements = []

    @event.listens_for(engine, "before_cursor_execute")
    def count_selects(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    app = FastAPI()
    app.include_router(finance.router)
    try:
        with TestClient(app) as client:
            yield client, statements
    finally:
        engine.dispose()


def test_payables_read_visible_suppliers_in_two_queries(payable_pages):
    client, statements = payable_pages
    url = "/api/finance/payables"
    with owned_tenant_scope(7):
        for size in (20, 200):
            statements.clear()
            response = client.get(url, params={"per_page": size, "status": "draft"})
            assert response.status_code == 200
            page = response.json()
            assert len(statements) == 2
            assert (page["page"], page["per_page"], page["total"]) == (1, size, 203)
            assert [row["id"] for row in page["data"]] == list(range(203, 203 - size, -1))
            for row in page["data"]:
                supplier = {203: "S1", 202: None, 201: None}.get(row["id"], f"S{row['id']}")
                assert row["supplier_name"] == supplier
                assert (row["total_amount"], row["paid_amount"], row["outstanding"]) == (
                    12.34,
                    2.04,
                    10.3,
                )
        assert client.get(url, params={"page": 40}).json()["data"] == []
        day = (date(2026, 1, 1) + timedelta(days=100)).isoformat()
        filtered = client.get(url, params={"start_date": day, "end_date": day}).json()
        assert [row["id"] for row in filtered["data"]] == [100]
    with owned_tenant_scope(8):
        page = client.get(url).json()
        assert page["total"] == 1 and page["data"][0]["supplier_name"] == "S201"


def test_missing_order_amounts_and_same_day_pages(trusted_actor):
    actor = trusted_actor()
    service = finance_app_service.FinanceAppService()
    with owned_tenant_scope(actor.tenant_id):
        assert service.get_dashboard()["data"]["total_payable"] == 0
        with actor.factory.begin() as db:
            supplier = Supplier(code="L-1", name="历史供应商")
            db.add(supplier)
            db.flush()
            for number, amount, paid in [("1", 100, null()), ("2", 50, 10)]:
                db.add(
                    PurchaseOrder(
                        order_no=number,
                        supplier_id=supplier.id,
                        order_date=date(2026, 1, 1),
                        total_amount=amount,
                        paid_amount=paid,
                        status="approved",
                    )
                )

        assert service.get_dashboard()["data"]["total_payable"] == 140
        assert service.get_payables(page=1, per_page=1)["data"][0]["order_no"] == "2"
        unpaid = service.get_payables(page=2, per_page=1)["data"][0]
        assert unpaid["order_no"] == "1" and unpaid["outstanding"] == 100
        with actor.factory.begin() as db:
            order = db.query(PurchaseOrder).filter_by(order_no="2").one()
            order.total_amount = null()

        assert service.get_dashboard()["data"]["total_payable"] is None
        unknown = service.get_payables(page=1, per_page=1)["data"][0]
        assert unknown["total_amount"] is None and unknown["outstanding"] is None
