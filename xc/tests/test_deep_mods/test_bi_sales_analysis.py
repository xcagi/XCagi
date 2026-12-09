"""Reconcile the BI read model to ERP confirmations and original order amounts."""

import os
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import insert
from sqlalchemy.orm import Session

from app.application.sales_lifecycle_service import SalesLifecycleService
from app.db.models import Customer, Product, SalesOrder, SalesOrderItem, UomCategory, UomUnit
from app.domain.context.current_request import owned_tenant_scope
from app.mod_sdk.mods_bus import import_mod_backend_py
from tests.fixtures.finance_ledger import ledger_storage

MOD_ID = "xcagi-bi"
MOD_DIR = Path(__file__).resolve().parents[2] / "mods" / "system" / MOD_ID
DAY = date(2026, 12, 5)


@pytest.mark.parametrize(
    "postgres",
    [False, True] if os.environ.get("XCAGI_TEST_POSTGRES_URL") else [False],
    ids=lambda pg: "postgres" if pg else "sqlite",
)
def test_confirmed_orders_reconcile_with_dates_status_and_source_documents(
    tmp_path, monkeypatch, postgres
):
    bi = import_mod_backend_py(str(MOD_DIR), MOD_ID, "analysis")
    with ledger_storage(tmp_path, monkeypatch, postgres=postgres, tenant_id=None) as engine:
        models = (Customer, Product, SalesOrder, SalesOrderItem, UomCategory, UomUnit)
        SalesOrder.metadata.create_all(engine, tables=[m.__table__ for m in models])

        def order(
            id_, *, tenant=11, currency="CNY", amount="1.10", paid="0", state="quote", **extra
        ):
            with engine.begin() as conn:
                conn.execute(
                    insert(SalesOrder.__table__).values(
                        id=id_,
                        order_no=f"BI-{id_}",
                        tenant_id=tenant,
                        customer_name="测试客户",
                        total_amount=Decimal(amount),
                        paid_amount=Decimal(paid),
                        state=state,
                        currency=currency,
                        **extra,
                    )
                )

        order(1, amount="10.11")
        order(2, amount="2.20", paid="1.01", currency="cny", payment_state="partial")
        order(3, amount="99.99", tenant=22)
        order(4, currency="USD", amount="3.33")
        order(5)  # Unconfirmed quote
        order(6, state="cancel", confirm_date=DAY)
        order(7, state="confirmed", confirm_date=DAY, backorder_of_id=1)
        order(8, state="confirmed", confirm_date=DAY, return_of_id=1)
        order(9, state="confirmed", confirm_date=DAY - timedelta(days=2))
        order(10, state="confirmed", confirm_date=DAY + timedelta(days=1))
        for id_, tenant in ((1, 11), (2, 11), (3, 22), (4, 11)):
            with owned_tenant_scope(tenant), Session(engine) as db:
                SalesLifecycleService(db, tenant, now=DAY).confirm(id_)
                db.commit()

        with owned_tenant_scope(11), Session(engine) as db:
            start = DAY - timedelta(days=1)
            report = bi.sales_report(db, 11, start, DAY, "CNY")
            assert report["kpis"] == {
                "order_count": 2,
                "order_amount": "12.31",
                "paid_amount": "1.01",
            }
            assert report["trend"] == [
                {
                    "date": start.isoformat(),
                    "order_count": 0,
                    "order_amount": "0.00",
                    "paid_amount": "0.00",
                },
                {"date": DAY.isoformat(), **report["kpis"]},
            ]
            assert [row["payment_state"] for row in report["breakdown"]] == ["partial", "unpaid"]
            for group in report["breakdown"]:
                details = bi.sales_orders(
                    db, 11, DAY, DAY, "CNY", payment_state=group["payment_state"]
                )
                assert group["order_count"] == details["total"] == 1
                (item,) = details["items"]
                assert (item["order_amount"], item["paid_amount"]) == (
                    group["order_amount"],
                    group["paid_amount"],
                )
                assert item["order_no"] == f"BI-{item['id']}"

            first = bi.sales_orders(db, 11, DAY, DAY, "CNY", page_size=1)
            second = bi.sales_orders(db, 11, DAY, DAY, "CNY", page_size=1, page=2)
            empty = bi.sales_orders(db, 11, DAY, DAY, "CNY", page_size=1, page=3)
            assert [first["items"][0]["id"], second["items"][0]["id"]] == [2, 1]
            assert empty["total"] == 2 and empty["items"] == []
            assert bi.sales_report(db, 11, DAY, DAY, "USD")["kpis"]["order_amount"] == "3.33"
            assert bi.sales_report(db, 11, DAY, DAY, "EUR")["kpis"]["order_count"] == 0
        with owned_tenant_scope(22), Session(engine) as db:
            assert bi.sales_report(db, 22, DAY, DAY, "CNY")["kpis"]["order_amount"] == "99.99"


def test_invalid_filters_rejected_before_loading_order_data():
    bi = import_mod_backend_py(str(MOD_DIR), MOD_ID, "analysis")
    for tenant, start, end, currency in (
        (None, DAY, DAY, "CNY"),
        (11, DAY, DAY + timedelta(days=366), "CNY"),
        (11, DAY, DAY - timedelta(days=1), "CNY"),
        (11, DAY, DAY, "ALL*"),
    ):
        with pytest.raises(ValueError):
            bi.sales_report(None, tenant, start, end, currency)
    for params in ({"page": 0}, {"page_size": 101}, {"payment_state": "arbitrary"}):
        with pytest.raises(ValueError):
            bi.sales_orders(None, 11, DAY, DAY, "CNY", **params)
