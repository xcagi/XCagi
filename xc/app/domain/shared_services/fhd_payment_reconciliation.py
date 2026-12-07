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
) -> dict[str, Any]:
    """汇总创建时间落在 [start, end) 的本地订单：按状态计数与金额，并列出需人工核对的异常单。"""
    from app.infrastructure.payment.order_store import list_orders

    start, end = _aware(start), _aware(end)
    rows = []
    all_orders = list_orders(require_complete=True) if include_activity else list_orders()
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
            has_confirmed_refund = False
            for kind, occurred_at, source_id, amount in _order_activity(order):
                if kind == "payment_observed":
                    if source_id in payment_ids:
                        raise ValueError("payment identity belongs to multiple orders")
                    payment_ids.add(source_id)
                has_confirmed_refund |= kind == "refund_confirmed"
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
                and not has_confirmed_refund
            ):
                issue = "退款状态缺少可核对的逐笔确认原件"
            if issue:
                anomalies.append({"out_trade_no": order["out_trade_no"], "issue": issue})
        snapshot["activity"] = activity
        if review_older_activity:
            snapshot["older_activity_counts"] = older_activity_counts
    return snapshot
