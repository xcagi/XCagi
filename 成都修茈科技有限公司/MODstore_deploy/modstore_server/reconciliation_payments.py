"""Merge original payment and refund observations in integer CNY cents."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal, DecimalException
from typing import Any

from fastapi import HTTPException
from sqlalchemy.exc import SQLAlchemyError

from modstore_server import payment_orders
from modstore_server.models import RefundRequest, Transaction


def incomplete(reason: str) -> HTTPException:
    return HTTPException(
        503, detail={"code": "payment_reconciliation_incomplete", "reason": reason}
    )


def utc_instant(value: Any) -> datetime:
    dt = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    return dt.astimezone(UTC).replace(tzinfo=None) if dt.tzinfo else dt


def _cents(value: Any) -> int:
    cents = Decimal(str(value)) * 100
    if not cents.is_finite() or cents <= 0 or cents != cents.to_integral_value():
        raise ValueError("invalid order amount")
    return int(cents)


def _report_amount(cents: int) -> float:
    # ReconciliationReport stores CNY using Numeric(12, 2).
    if not 0 <= cents <= 999_999_999_999:
        raise incomplete("amount_exceeds_report_precision")
    return cents / 100


def _identity(value: Any) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError("missing original identity")
    return value


def host_activity(envelope: Any, start: datetime, end: datetime) -> dict[str, Any]:
    if not isinstance(envelope, dict) or envelope.get("success") is not True:
        raise ValueError("missing host response")
    snap = envelope.get("fhd_host_snapshot")
    if (
        not isinstance(snap, dict)
        or utc_instant(snap.get("period_start")) != start
        or utc_instant(snap.get("period_end")) != end
        or not isinstance(snap.get("orders"), list)
        or not isinstance(snap.get("totals"), dict)
        or not isinstance(snap.get("anomalies"), list)
        or not isinstance(snap.get("activity"), list)
    ):
        raise ValueError("incomplete host activity")
    payments = {}
    refunds = {}
    trade_ids = set()
    for row in snap["activity"]:
        if (
            not isinstance(row, dict)
            or not start <= utc_instant(row.get("occurred_at")) < end
        ):
            raise ValueError("invalid host activity")
        number = _identity(row.get("out_trade_no"))
        source = _identity(row.get("source_id"))
        kind = row.get("kind")
        if kind == "pending_overdue":
            continue
        cents = row.get("amount_cents")
        if type(cents) is not int or cents <= 0:
            raise ValueError("invalid host amount")
        if (
            kind == "payment_observed"
            and number not in payments
            and source not in trade_ids
        ):
            payments[number] = (cents, source)
            trade_ids.add(source)
        elif kind == "refund_confirmed" and (number, source) not in refunds:
            refunds[number, source] = cents
        else:
            raise ValueError("ambiguous host activity")
    return {
        "payments": payments,
        "refunds": refunds,
        "snapshot": {
            key: snap[key]
            for key in ("period_start", "period_end", "orders", "totals", "anomalies")
        },
    }


def _account_refunds(session, orders, start: datetime, end: datetime):
    """Read the receipt committed by the account refund route before its JSON update."""
    by_number = {order["out_trade_no"]: order for order in orders}
    confirmed_orders = set()
    refunds = {}
    rows = session.query(Transaction).filter(
        Transaction.txn_type == "refund",
        Transaction.status == "completed",
        Transaction.idempotency_key.startswith("refund:"),
    )
    for row in rows.yield_per(500):
        allocation = json.loads(row.allocation_json)
        if not isinstance(allocation, dict):
            raise TypeError("invalid account refund allocation")
        number = _identity(allocation.get("source_order_id"))
        cents = _cents(allocation.get("refund_amount"))
        key = f"refund:{row.user_id}:" + hashlib.sha256(number.encode()).hexdigest()
        order = by_number.get(number)
        if (
            not order
            or order.get("status") != "paid"
            or str(order.get("user_id")) != str(row.user_id)
            or row.idempotency_key != key
            or number in confirmed_orders
        ):
            raise ValueError("inconsistent account refund identity")
        if (
            cents > _cents(order.get("total_amount"))
            or row.credit_source not in {"cash", "membership"}
            or row.amount * 100 != (-cents if row.credit_source == "cash" else 0)
        ):
            raise ValueError("inconsistent account refund amount")
        confirmed_orders.add(number)
        if start <= utc_instant(row.created_at) < end:
            # This internal ledger key is not a provider refund request number.
            refunds[number, ("transaction", row.id)] = cents
    return confirmed_orders, refunds


def payment_totals(
    session, start: datetime, end: datetime, host: dict[str, Any]
) -> dict[str, Any]:
    try:
        orders, _ = payment_orders.list_orders(require_complete=True, limit=None)
        payments = {}
        account_orders, refunds = _account_refunds(session, orders, start, end)
        market_trades = {}
        confirmed = session.query(RefundRequest).filter(
            RefundRequest.status == "refunded"
        )
        if confirmed.filter(RefundRequest.updated_at.is_(None)).first() is not None:
            raise ValueError("confirmed market refund timestamp missing")
        # The market writes its SQL refund before setting the local JSON refund flag.
        flagged = {order["out_trade_no"] for order in orders if order.get("refunded")}
        confirmed_orders = set(account_orders)
        if flagged or account_orders:
            for (number,) in confirmed.with_entities(RefundRequest.order_no).distinct():
                if number in account_orders:
                    raise ValueError("refund sources cannot be correlated")
                if number in flagged:
                    confirmed_orders.add(number)
        for row in confirmed.filter(
            RefundRequest.updated_at >= start, RefundRequest.updated_at < end
        ):
            refunds[_identity(row.order_no), row.id] = _cents(row.amount)
        for order in orders:
            if not isinstance(order.get("status"), str) or not order["status"]:
                raise ValueError("missing market payment status")
            if order.get("status") != "paid":
                continue
            number = _identity(order.get("out_trade_no"))
            if start <= utc_instant(order.get("paid_at")) < end:
                cents = _cents(order.get("total_amount"))
                trade = _identity(order["trade_no"]) if order.get("trade_no") else None
                if number in payments or (trade and trade in market_trades):
                    raise ValueError("ambiguous market payment identity")
                payments[number] = (cents, trade)
                if trade:
                    market_trades[trade] = number
            # Older JSON-only refunds require the recorded time and value.
            if (
                order.get("refunded")
                and number not in confirmed_orders
                and start <= utc_instant(order.get("refunded_at")) < end
            ):
                key = (number, _identity(order.get("out_request_no")))
                refunds[key] = _cents(order.get("refund_amount"))

        market_count = len(payments)
        market_cents = sum(cents for cents, _ in payments.values())
        for number, (cents, trade) in host["payments"].items():
            if trade in market_trades and market_trades[trade] != number:
                raise ValueError("inconsistent merchant identity")
            if number in payments:
                market_amount, market_trade = payments[number]
                if market_amount != cents or (market_trade and market_trade != trade):
                    raise ValueError("inconsistent mirrored payment")
            else:
                payments[number] = (cents, trade)
        unidentified_refunds = {
            number
            for number, source in refunds
            if not isinstance(source, str) or not source
        }
        for key, cents in host["refunds"].items():
            number, _ = key
            if key in refunds:
                if refunds[key] != cents:
                    raise ValueError("inconsistent mirrored refund amount")
            elif number in unidentified_refunds:
                # Older market refunds do not carry a provider request number.
                raise ValueError("refund sources cannot be correlated")
            else:
                refunds[key] = cents
    except (ValueError, TypeError, OSError, DecimalException, SQLAlchemyError) as exc:
        raise incomplete("market_payment_evidence_unavailable_or_conflicting") from exc

    host_cents = sum(cents for cents, _ in host["payments"].values())
    return {
        "total_orders": len(payments),
        "total_gmv": _report_amount(sum(cents for cents, _ in payments.values())),
        "refunds_count": len(refunds),
        "refunds_amount": _report_amount(sum(refunds.values())),
        "modstore_payment_orders": {
            "total_orders": market_count,
            "total_gmv": _report_amount(market_cents),
        },
        "fhd_host_orders": {
            **host["snapshot"],
            "included": True,
            "total_orders": len(host["payments"]),
            "total_gmv": _report_amount(host_cents),
        },
    }
