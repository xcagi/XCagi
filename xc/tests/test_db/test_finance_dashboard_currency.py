"""Reconcile dashboard amounts to original manual postings in both supported databases."""

from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db.models import FinancialTransaction, PurchaseOrder, ShipmentRecord, Supplier
from app.db.models.inventory import Warehouse
from app.domain.context.current_request import owned_tenant_scope
from app.domain.shared_services.tools_workflow_erp import _registered_router_finance
from app.fastapi_routes.finance import router
from tests.fixtures.finance_ledger import ledger_storage


@pytest.mark.parametrize("postgres", [False, True], ids=["sqlite", "postgres"])
def test_manual_currency_totals_reconcile_to_original_transactions(tmp_path, monkeypatch, postgres):
    with ledger_storage(tmp_path, monkeypatch, postgres=postgres) as engine:
        for model in (Warehouse, Supplier, PurchaseOrder, ShipmentRecord):
            model.__table__.create(engine)
        app = FastAPI()
        app.include_router(router)
        client = TestClient(app)
        start = datetime(2026, 12, 1)
        end = datetime(2026, 12, 31, 23, 59, 59, 999999)
        period = {"start_date": start.isoformat(), "end_date": end.isoformat()}

        def post(currency, kind, amount, when=start, status="completed", tenant=1):
            params = {
                "transaction_type": kind,
                "amount": amount,
                "status": status,
                "transaction_date": when.isoformat(),
            }
            if currency is not None:
                params["currency"] = currency
            with owned_tenant_scope(tenant):
                result = _registered_router_finance("create_transaction", params, {}, "", "")
            assert result["success"], result
            return result["data"]["id"]

        def read():
            response = client.get("/api/finance/dashboard", params=period)
            assert response.status_code == 200
            return response.json()

        def totals(receipt, payment, groups):
            data = read()["data"]
            assert (data["manual_currency"], data["manual_receipt"], data["manual_payment"]) == (
                "CNY",
                receipt,
                payment,
            )
            assert data["manual_by_currency"] == groups

        totals(0, 0, {})
        # Only the omitted currency defaults to CNY on the formal write path.
        cny_receipt = post(None, "receipt", "100.01")
        post("CNY", "payment", "30.03", end)
        cny = {"receipt": 100.01, "payment": 30.03}
        totals(100.01, 30.03, {"CNY": cny})
        usd_first = post("USD", "receipt", "100.10")
        usd_last = post("USD", "receipt", "0.20", end)
        post("USD", "payment", "20.02", end)
        post("EUR", "payment", "0.05")
        post("USD", "receipt", "999.99", start - timedelta(microseconds=1))
        post("USD", "receipt", "777.77", end + timedelta(microseconds=1))
        post("USD", "receipt", "888.88", status="pending")
        post("USD", "receivable", "666.66")
        post("USD", "receipt", "44.44", tenant=2)
        totals(
            100.01,
            30.03,
            {
                "CNY": cny,
                "USD": {"receipt": 100.30, "payment": 20.02},
                "EUR": {"receipt": 0, "payment": 0.05},
            },
        )
        with owned_tenant_scope(2):
            totals(0, 0, {"USD": {"receipt": 44.44, "payment": 0}})
        table = FinancialTransaction.__table__
        with engine.connect() as connection:
            posted = connection.execute(
                select(table.c.currency, table.c.amount)
                .where(table.c.id.in_([cny_receipt, usd_first, usd_last]))
                .order_by(table.c.id)
            ).all()
            assert posted == [
                ("CNY", Decimal("100.01")),
                ("USD", Decimal("100.10")),
                ("USD", Decimal("0.20")),
            ]

        post("", "payment", "1.00")
        result = read()
        assert result["success"] is False and result["error_code"] == "manual_currency_missing"
        client.close()
