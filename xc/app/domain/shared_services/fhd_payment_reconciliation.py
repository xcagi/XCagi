"""FHD 支付订单对账区间快照（MODstore reconciliation 合并用）。"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

STALE_PENDING = timedelta(hours=24)


def _parse_dt(value: str | None) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _anomaly(order: dict[str, Any], end: datetime) -> str | None:
    status = order.get("status")
    if status == "paid" and not (order.get("trade_no") and _parse_dt(order.get("paid_at"))):
        return "已标记支付但缺少支付宝交易号或支付时间"
    created = _parse_dt(order.get("created_at"))
    if status == "pending_payment" and created and end - _aware(created) > STALE_PENDING:
        return "待支付超过 24 小时仍未关闭"
    return None


def _order_activity(order: dict[str, Any]) -> Iterator[tuple[str, datetime, str, int | None]]:
    """Read immutable local observations, without treating a callback retry as a payment."""
    number = order.get("out_trade_no")
    if not isinstance(number, str) or not number.strip():
        raise ValueError("missing payment order identity")
    paid = _parse_dt(order.get("paid_at"))
    if order.get("trade_no") and paid:
        if not isinstance(order["trade_no"], str) or not order["trade_no"].strip():
            raise ValueError("invalid original payment identity")
        cents = order.get("amount_cents")
        if type(cents) is not int or cents <= 0:
            raise ValueError("invalid payment amount")
        yield "payment_observed", _aware(paid), order["trade_no"], cents

    attempts = order.get("refund_attempts", {})
    if not isinstance(attempts, dict):
        raise ValueError("invalid refund attempts")
    for request_id, attempt in attempts.items():
        if not isinstance(attempt, dict):
            raise ValueError("invalid refund record")
        if attempt.get("state") != "confirmed":
            continue
        confirmed = _parse_dt(attempt.get("confirmed_at"))
        cents = attempt.get("amount_cents")
        if (
            not request_id
            or request_id != attempt.get("out_request_no")
            or confirmed is None
            or type(cents) is not int
            or cents <= 0
        ):
            raise ValueError("invalid confirmed refund evidence")
        yield "refund_confirmed", _aware(confirmed), request_id, cents
    created = _parse_dt(order.get("created_at"))
    if order.get("status") == "pending_payment" and created:
        yield "pending_overdue", _aware(created) + STALE_PENDING, number, None


def compute_fhd_period_snapshot(
    start: datetime,
    end: datetime,
    *,
    include_activity: bool = False,
    review_older_activity: bool = False,
    require_settled_source: bool = False,
    require_order_source: bool = False,
) -> dict[str, Any]:
    """汇总创建时间落在 [start, end) 的本地订单：按状态计数与金额，并列出需人工核对的异常单。"""
    from app.di.registry import get_service_registry

    start, end = _aware(start), _aware(end)
    rows = []
    all_orders = get_service_registry().list_payment_orders(
        require_complete=include_activity,
        require_source=require_settled_source or require_order_source,
    )
    for order in all_orders:
        created = _parse_dt(order.get("created_at"))
        if created and start <= _aware(created) < end:
            rows.append(order)
    totals: dict[str, dict[str, int]] = {}
    anomalies = []
    for order in rows:
        bucket = totals.setdefault(
            str(order.get("status") or "unknown"), {"count": 0, "amount_cents": 0}
        )
        bucket["count"] += 1
        bucket["amount_cents"] += int(order.get("amount_cents") or 0)
        if not include_activity and (issue := _anomaly(order, end)):
            anomalies.append({"out_trade_no": order.get("out_trade_no"), "issue": issue})
    keys = (
        "out_trade_no",
        "plan_id",
        "status",
        "amount_cents",
        "trade_no",
        "created_at",
        "paid_at",
    )
    snapshot = {
        "period_start": start.isoformat(),
        "period_end": end.isoformat(),
        "orders": [{k: order.get(k) for k in keys} for order in rows],
        "totals": totals,
        "anomalies": anomalies,
    }
    if include_activity:
        activity = []
        payment_ids: set[str] = set()
        older_activity_counts: dict[str, int] = {}
        for order in all_orders:
            issue = _anomaly(order, end)
            confirmed_refund_cents = 0
            has_payment = False
            for kind, occurred_at, source_id, amount in _order_activity(order):
                if kind == "payment_observed":
                    has_payment = True
                    if source_id in payment_ids:
                        raise ValueError("payment identity belongs to multiple orders")
                    payment_ids.add(source_id)
                if kind == "refund_confirmed" and amount is not None:
                    confirmed_refund_cents += amount
                if review_older_activity and occurred_at < start:
                    older_activity_counts[kind] = older_activity_counts.get(kind, 0) + 1
                if start <= occurred_at < end:
                    activity.append(
                        {
                            "kind": kind,
                            "out_trade_no": order["out_trade_no"],
                            "source_id": source_id,
                            "occurred_at": occurred_at.isoformat(),
                            "amount_cents": amount,
                        }
                    )
            if (
                order.get("status") in {"refunded", "partially_refunded"}
                and not confirmed_refund_cents
            ):
                if require_settled_source:
                    raise ValueError("missing confirmed refund evidence")
                issue = "退款状态缺少可核对的逐笔确认原件"
            if require_settled_source and confirmed_refund_cents:
                original = order.get("amount_cents")
                recorded = order.get("refunded_amount_cents", confirmed_refund_cents)
                if (
                    type(original) is not int
                    or confirmed_refund_cents > original
                    or type(recorded) is not int
                    or recorded != confirmed_refund_cents
                    or (order.get("status") == "refunded" and confirmed_refund_cents != original)
                ):
                    raise ValueError("confirmed refund evidence does not reconcile")
            if (
                require_settled_source
                and not has_payment
                and order.get("status")
                in {
                    "paid",
                    "paid_pending_fulfillment",
                    "partially_refunded",
                    "refunded",
                    "refund_pending_reconciliation",
                }
            ):
                raise ValueError("missing original payment evidence")
            if issue:
                anomalies.append({"out_trade_no": order["out_trade_no"], "issue": issue})
        snapshot["activity"] = activity
        if review_older_activity:
            snapshot["older_activity_counts"] = older_activity_counts
    return snapshot
