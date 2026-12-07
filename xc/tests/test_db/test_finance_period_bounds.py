"""Financial reports must reconcile timestamped shipments and calendar-date purchases."""

from datetime import date, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event

from app.db.models import FinancialTransaction, PurchaseOrder, ShipmentRecord, Supplier
from app.fastapi_routes.finance import router


@pytest.fixture
def finance_client(tmp_sqlite_db, monkeypatch):
    _, factory = tmp_sqlite_db
    with factory.begin() as db:
        supplier = Supplier(tenant_id=1, code="S1", name="Test supplier")
        db.add(supplier)
        db.flush()
        for day, amount in (
            (date(2024, 2, 1), 20),
            (date(2024, 2, 29), 30),
            (date(2024, 3, 1), 7),
        ):
            db.add(
                PurchaseOrder(
                    tenant_id=1,
                    supplier_id=supplier.id,
                    order_no=day.isoformat(),
                    order_date=day,
                    total_amount=amount + 1,
                    paid_amount=amount,
                )
            )
        for when, amount in (
            (datetime(2024, 2, 1, 11, 59), 5),
            (datetime(2024, 2, 1, 12, 10), 15),
            (datetime(2024, 2, 29, 23, 59, 59, 1), 60),
            (datetime(2024, 2, 29, 23, 59, 59, 999999), 100),
            (datetime(2024, 3, 1), 9),
            (datetime.max, 11),
        ):
            db.add(
                ShipmentRecord(
                    tenant_id=1,
                    purchase_unit="U",
                    product_name="P",
                    quantity_kg=1,
                    quantity_tins=1,
                    created_at=when,
                    amount=amount,
                )
            )
        for tenant, kind, amount, status, when in (
            (1, "receipt", 100, "completed", datetime(2024, 1, 31)),
            (1, "payment", 30, "completed", datetime(2024, 1, 31)),
            (1, "receipt", 250, "completed", datetime(2024, 2, 1, 12)),
            (1, "payment", 80, "completed", datetime(2024, 2, 1, 14)),
            (1, "receipt", 1, "completed", datetime(2024, 2, 1, 14, 0, 0, 1)),
            (1, "payment", 999, "pending", datetime(2024, 2, 1, 13)),
            (2, "receipt", 888, "completed", datetime(2024, 2, 1, 13)),
        ):
            db.add(
                FinancialTransaction(
                    tenant_id=tenant,
                    transaction_type=kind,
                    amount=amount,
                    status=status,
                    transaction_date=when,
                )
            )
    monkeypatch.setattr("app.db.session.SessionLocal", factory)
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        yield client


def test_months_reconcile_to_source_rows(finance_client):
    months = finance_client.get("/api/finance/trend", params={"year": 2024}).json()["data"]
    assert months[1] == {"month": "2024-02", "revenue": 180, "cost": 50, "profit": 130}
    assert months[2] == {"month": "2024-03", "revenue": 9, "cost": 7, "profit": 2}
    assert sum(row["revenue"] for row in months) == 189
    assert sum(row["cost"] for row in months) == 57


def test_last_supported_year_includes_last_microsecond(finance_client):
    months = finance_client.get("/api/finance/trend", params={"year": 9999}).json()["data"]
    assert months[-1] == {"month": "9999-12", "revenue": 11, "cost": 0, "profit": 11}


def test_dashboard_keeps_shipment_time_and_purchase_date(finance_client):
    period = {"start_date": "2024-02-01T12:00:00", "end_date": "2024-02-01T14:00:00"}
    data = finance_client.get("/api/finance/dashboard", params=period).json()["data"]
    assert data["total_revenue"] == 15
    assert data["total_cost"] == 20
    assert data["gross_profit"] == -5


def test_payables_includes_order_on_first_day(finance_client):
    period = {"start_date": "2024-02-01", "end_date": "2024-02-01"}
    result = finance_client.get("/api/finance/payables", params=period).json()
    assert result["total"] == 1
    assert [(row["order_no"], row["outstanding"]) for row in result["data"]] == [("2024-02-01", 1)]


@pytest.mark.parametrize(
    ("period", "receipt", "payment"),
    [
        ({"start_date": "2024-01-01", "end_date": "2024-01-31"}, 100, 30),
        ({"start_date": "2024-02-01T12:00:00", "end_date": "2024-02-01T14:00:00"}, 250, 80),
        ({"start_date": "2024-02-01T14:00:00"}, 1, 80),
        ({"end_date": "2024-02-01T12:00:00"}, 350, 30),
        ({"start_date": "2024-03-01"}, 0, 0),
        ({}, 351, 110),
    ],
)
def test_dashboard_manual_flows_follow_report_period(finance_client, period, receipt, payment):
    response = finance_client.get("/api/finance/dashboard", params=period)
    assert response.status_code == 200
    data = response.json()["data"]
    assert (data["manual_receipt"], data["manual_payment"]) == (receipt, payment)


def test_monthly_trend_uses_two_aggregate_queries(finance_client, tmp_sqlite_db):
    engine, _ = tmp_sqlite_db
    statements = []

    def record_aggregate(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT") and "sum(" in statement.lower():
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", record_aggregate)
    try:
        response = finance_client.get("/api/finance/trend", params={"year": 2024})
    finally:
        event.remove(engine, "before_cursor_execute", record_aggregate)
    assert response.status_code == 200
    months = response.json()["data"]
    assert len(months) == 12
    assert months[0] == {"month": "2024-01", "revenue": 0, "cost": 0, "profit": 0}
    assert months[1] == {"month": "2024-02", "revenue": 180, "cost": 50, "profit": 130}
    assert len(statements) == 2
