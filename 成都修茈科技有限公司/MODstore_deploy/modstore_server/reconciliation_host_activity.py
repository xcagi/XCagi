"""Translate the authoritative host activity receipt into market reconciliation totals."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any


def utc_naive(value: datetime) -> datetime:
    return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo else value


def order_cents(order: dict[str, Any]) -> int:
    try:
        cents = Decimal(str(order.get("total_amount"))) * 100
        if not cents.is_finite() or cents < 0 or cents != cents.to_integral_value():
            raise ValueError("invalid market payment amount")
        return int(cents)
    except (InvalidOperation, TypeError) as exc:
        raise ValueError("invalid market payment amount") from exc


def _identity(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("missing reconciliation identity")
    return value


def _market_index(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    indexed = {}
    for row in rows:
        number = _identity(row.get("out_trade_no"))
        if number in indexed:
            raise ValueError("duplicate market order identity")
        indexed[number] = row
    return indexed


def host_activity_totals(
    snapshot: dict[str, Any],
    start: datetime,
    end: datetime,
    market_paid: list[dict[str, Any]],
    market_refunded: list[dict[str, Any]],
) -> tuple[dict[str, int], dict[str, int]]:
    """Return full host and non-overlapping host totals, in integer cents."""
    activity = snapshot.get("activity")
    if not isinstance(activity, list):
        raise ValueError("missing authoritative host activity")
    for field, expected in (("period_start", start), ("period_end", end)):
        if utc_naive(datetime.fromisoformat(_identity(snapshot.get(field)))) != utc_naive(expected):
            raise ValueError("host snapshot period mismatch")

    payments: dict[str, tuple[str, int]] = {}
    payment_ids: set[str] = set()
    refunds: dict[str, int] = {}
    refund_ids: set[tuple[str, str]] = set()
    for event in activity:
        if not isinstance(event, dict):
            raise ValueError("invalid host activity record")
        kind = event.get("kind")
        if kind == "pending_overdue":
            continue
        if kind not in {"payment_observed", "refund_confirmed"}:
            raise ValueError("unknown host activity kind")
        number = _identity(event.get("out_trade_no"))
        source_id = _identity(event.get("source_id"))
        amount = event.get("amount_cents")
        occurred = utc_naive(datetime.fromisoformat(_identity(event.get("occurred_at"))))
        if not utc_naive(start) <= occurred < utc_naive(end) or type(amount) is not int or amount <= 0:
            raise ValueError("invalid host activity evidence")
        if kind == "payment_observed":
            if number in payments or source_id in payment_ids:
                raise ValueError("duplicate host payment identity")
            payments[number] = (source_id, amount)
            payment_ids.add(source_id)
        else:
            identity = (number, source_id)
            if identity in refund_ids:
                raise ValueError("duplicate host refund identity")
            refund_ids.add(identity)
            refunds[number] = refunds.get(number, 0) + amount

    paid_index = _market_index(market_paid)
    refunded_index = _market_index(market_refunded)
    market_trade_ids: dict[str, str] = {}
    for number, row in paid_index.items():
        trade = row.get("trade_no")
        if trade:
            trade = _identity(trade)
            if trade in market_trade_ids:
                raise ValueError("duplicate market payment identity")
            market_trade_ids[trade] = number

    extra_paid = {}
    for number, (trade, amount) in payments.items():
        if trade in market_trade_ids and market_trade_ids[trade] != number:
            raise ValueError("conflicting cross-service payment identity")
        row = paid_index.get(number)
        if row is None:
            extra_paid[number] = amount
        elif order_cents(row) != amount or (row.get("trade_no") and row["trade_no"] != trade):
            raise ValueError("conflicting cross-service payment evidence")

    extra_refunds = {}
    for number, amount in refunds.items():
        row = refunded_index.get(number)
        if row is None:
            extra_refunds[number] = amount
        elif order_cents(row) != amount:
            raise ValueError("conflicting cross-service refund evidence")

    full = {
        "total_orders": len(payments),
        "gmv_cents": sum(amount for _, amount in payments.values()),
        "refunds_count": len(refunds),
        "refunds_cents": sum(refunds.values()),
    }
    extra = {
        "total_orders": len(extra_paid),
        "gmv_cents": sum(extra_paid.values()),
        "refunds_count": len(extra_refunds),
        "refunds_cents": sum(extra_refunds.values()),
    }
    return full, extra
