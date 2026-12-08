"""Purchasing, reporting and dashboard reads must agree on calendar-date orders."""

from datetime import date, datetime
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db.models import PurchaseInbound, PurchaseOrder, SalesOrder, Supplier, Warehouse
from app.domain.shared_services import (
    purchase_service,
    purchase_service_supplier_mixin,
    report_service,
)
from app.fastapi_routes import purchase, reports


@pytest.fixture
def purchase_ledger(tmp_sqlite_db, monkeypatch):
    _, sessions = tmp_sqlite_db
    monkeypatch.setattr(purchase_service, "get_db", sessions)
    monkeypatch.setattr(purchase_service_supplier_mixin, "_get_db", sessions)
    monkeypatch.setattr(report_service, "get_db", sessions)
    with sessions.begin() as db:
        supplier = Supplier(code="S1", name="Calendar supplier")
        warehouse = Warehouse(code="W1", name="Calendar warehouse")
        db.add_all([supplier, warehouse])
        db.flush()
        for order_no, day, amount in (
            ("PO-JAN", date(2024, 1, 31), 50),
            ("PO-FEB1", date(2024, 2, 1), 11),
            ("PO-FEB2", date(2024, 2, 2), 22),
            ("PO-FEB29", date(2024, 2, 29), 13),
            ("PO-MAR", date(2024, 3, 1), 30),
            ("PO-DEC", date(2024, 12, 31), 41),
            ("PO-NEXT-YEAR", date(2025, 1, 1), 54),
        ):
            db.add(
                PurchaseOrder(
                    order_no=order_no,
                    order_date=day,
                    total_amount=amount,
                    supplier_id=supplier.id,
                    status="approved",
                )
            )
            db.add(
                PurchaseInbound(
                    inbound_no=order_no.replace("PO-", "PI-"),
                    inbound_date=day,
                    supplier_id=supplier.id,
                    warehouse_id=warehouse.id,
                )
            )
        db.add_all(
            [
                SalesOrder(
                    order_no="SO-JAN",
                    created_at=datetime(2024, 1, 31, 23, 59, 59, 999999),
                    total_amount=40,
                ),
                SalesOrder(order_no="SO-FEB", created_at=datetime(2024, 2, 1), total_amount=7),
                SalesOrder(
                    order_no="SO-FEB29",
                    created_at=datetime(2024, 2, 29, 23, 59, 59, 999999),
                    total_amount=8,
                ),
                SalesOrder(order_no="SO-MAR", created_at=datetime(2024, 3, 1), total_amount=19),
                SalesOrder(
                    order_no="SO-DEC",
                    created_at=datetime(2024, 12, 31, 23, 59, 59, 999999),
                    total_amount=29,
                ),
                SalesOrder(
                    order_no="SO-NEXT-YEAR", created_at=datetime(2025, 1, 1), total_amount=39
                ),
            ]
        )


@pytest.fixture
def client(purchase_ledger):
    app = FastAPI()
    app.include_router(purchase.router)
    app.include_router(reports.router)
    with TestClient(app) as client:
        yield client


@pytest.mark.parametrize(
    ("path", "key", "expected"),
    [
        ("/api/purchase/orders", "order_no", "PO-FEB1"),
        ("/api/purchase/inbounds", "inbound_no", "PI-FEB1"),
    ],
)
def test_purchase_lists_include_first_day(client, path, key, expected):
    response = client.get(path, params={"start_date": "2024-02-01", "end_date": "2024-02-01"})
    response.raise_for_status()
    result = response.json()
    assert result["total"] == 1
    assert [row[key] for row in result["data"]] == [expected]


def test_order_inbound_receipts_page_by_original_order_and_stable_id(client, tmp_sqlite_db):
    _, sessions = tmp_sqlite_db
    with sessions.begin() as db:
        order_id = db.query(PurchaseOrder).filter_by(order_no="PO-FEB1").one().id
        matched = db.query(PurchaseInbound).filter(
            PurchaseInbound.inbound_no.in_(["PI-FEB1", "PI-FEB2"])
        ).order_by(PurchaseInbound.id.desc()).all()
        expected = [row.inbound_no for row in matched]
        for row in matched:
            row.order_id = order_id
            row.created_at = datetime(2024, 2, 2, 12)
    for page, number in enumerate(expected, start=1):
        result = client.get("/api/purchase/inbounds", params={
            "order_id": order_id, "page": page, "per_page": 1
        }).json()
        assert result["total"] == len(expected) == 2
        assert [row["inbound_no"] for row in result["data"]] == [number]


def test_purchase_report_compares_the_order_calendar_date(client):
    response = client.get(
        "/api/report/purchase",
        params={
            "start_date": "2024-02-01T09:00:00",
            "end_date": "2024-02-01T17:00:00",
            "group_by": "status",
        },
    )
    response.raise_for_status()
    assert response.json()["data"] == [{"status": "approved", "order_count": 1, "total_amount": 11}]


@pytest.mark.parametrize("bound", [date(2024, 2, 1), datetime(2024, 2, 1, 12)])
def test_purchase_summary_supports_existing_date_and_datetime_bounds(purchase_ledger, bound):
    result = purchase_service.PurchaseService().get_purchase_summary(bound, bound)
    assert result["data"] == {"approved": {"count": 1, "amount": 11}}


@pytest.mark.parametrize(
    ("today", "purchases", "sales"),
    [
        (datetime(2024, 2, 29, 12), (3, 46), (2, 15)),
        (datetime(2024, 12, 31, 12), (1, 41), (1, 29)),
    ],
)
def test_dashboard_counts_only_the_target_month(client, today, purchases, sales):
    with patch.object(report_service, "datetime", wraps=datetime) as clock:
        clock.now.return_value = today
        response = client.get("/api/report/dashboard")
    response.raise_for_status()
    data = response.json()["data"]
    assert data["monthly_purchases"] == {"order_count": purchases[0], "total_amount": purchases[1]}
    assert data["monthly_sales"] == {"order_count": sales[0], "total_amount": sales[1]}
    assert data["alerts"]["pending_orders"] == 7
