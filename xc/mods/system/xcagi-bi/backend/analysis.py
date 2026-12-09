"""Read-only BI for confirmed primary ERP orders, grouped by their confirmation date."""

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, select

from app.mod_sdk.db_models import SalesOrder


@dataclass
class _Totals:
    order_count: int = 0
    order_amount: Decimal = Decimal("0.00")
    paid_amount: Decimal = Decimal("0.00")

    def add(self, count, amount, paid):
        self.order_count += count
        self.order_amount += amount or 0
        self.paid_amount += paid or 0

    def result(self):
        return {
            "order_count": self.order_count,
            "order_amount": format(self.order_amount, ".2f"),
            "paid_amount": format(self.paid_amount, ".2f"),
        }


def _order_scope(tenant, start, end, currency):
    if type(tenant) is not int or tenant <= 0:
        raise ValueError("缺少有效企业身份")
    if not 0 <= (end - start).days < 366:
        raise ValueError("请选择起止有序且不超过 366 天的日期范围")
    if not isinstance(currency, str) or not re.fullmatch(r"[A-Za-z]{3}", currency):
        raise ValueError("币种须使用三位英文字母")
    return (
        SalesOrder.tenant_id == tenant,
        SalesOrder.state == "confirmed",
        SalesOrder.confirm_date.between(start, end),
        SalesOrder.backorder_of_id.is_(None),
        SalesOrder.return_of_id.is_(None),
        func.upper(func.trim(SalesOrder.currency)) == currency.upper(),
    )


def sales_report(db, tenant: int, start: date, end: date, currency: str):
    filters = _order_scope(tenant, start, end, currency)
    day, state = SalesOrder.confirm_date, SalesOrder.payment_state
    amount, paid = SalesOrder.total_amount, SalesOrder.paid_amount
    if db.get_bind().dialect.name == "sqlite":
        # SQLite SUM converts fractional NUMERIC values to binary floats.
        # Stream the same two-decimal source values that appear on the detail page.
        stmt = select(day, state, amount, paid).where(*filters).execution_options(yield_per=500)
        groups = ((d, s, 1, a, p) for d, s, a, p in db.execute(stmt))
    else:
        stmt = (
            select(day, state, func.count(), func.sum(amount), func.sum(paid))
            .where(*filters)
            .group_by(day, state)
        )
        groups = db.execute(stmt)

    totals = _Totals()
    daily = defaultdict(_Totals)
    by_state = defaultdict(_Totals)
    for day_value, state_value, count, amount_value, paid_value in groups:
        for bucket in (totals, daily[day_value], by_state[state_value]):
            bucket.add(count, amount_value, paid_value)

    days = (start + timedelta(days=n) for n in range((end - start).days + 1))
    return {
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "currency": currency.upper(),
        "kpis": totals.result(),
        "trend": [{"date": d.isoformat(), **daily[d].result()} for d in days],
        "breakdown": [
            {"payment_state": state, **values.result()}
            for state, values in sorted(by_state.items())
        ],
    }


def sales_orders(
    db,
    tenant: int,
    start: date,
    end: date,
    currency: str,
    *,
    payment_state=None,
    page=1,
    page_size=25,
):
    filters = _order_scope(tenant, start, end, currency)
    if type(page) is not int or page < 1 or type(page_size) is not int or not 1 <= page_size <= 100:
        raise ValueError("页码须大于零，每页限 1 至 100 条")
    if payment_state is not None:
        if payment_state not in ("unpaid", "partial", "paid", "refunded"):
            raise ValueError("不支持的收款状态")
        filters += (SalesOrder.payment_state == payment_state,)

    stmt = select(
        SalesOrder.id,
        SalesOrder.order_no,
        SalesOrder.confirm_date,
        SalesOrder.customer_name,
        SalesOrder.payment_state,
        SalesOrder.total_amount,
        SalesOrder.paid_amount,
        func.count().over().label("total"),
    ).where(*filters)
    offset = (page - 1) * page_size
    # Bound a valid Python integer to the signed offset accepted by both SQL drivers.
    rows = db.execute(
        stmt.order_by(SalesOrder.confirm_date.desc(), SalesOrder.id.desc())
        .limit(page_size)
        .offset(min(offset, 2**63 - 1))
    ).all()
    if rows:
        total = rows[0].total
    elif page == 1:
        total = 0
    else:
        total = db.scalar(select(func.count(SalesOrder.id)).where(*filters))
    return {
        "page": page,
        "page_size": page_size,
        "total": total,
        "items": [
            {
                "id": row.id,
                "order_no": row.order_no,
                "date": row.confirm_date.isoformat(),
                "customer_name": row.customer_name,
                "payment_state": row.payment_state,
                "order_amount": format(row.total_amount or 0, ".2f"),
                "paid_amount": format(row.paid_amount or 0, ".2f"),
            }
            for row in rows
        ],
    }
