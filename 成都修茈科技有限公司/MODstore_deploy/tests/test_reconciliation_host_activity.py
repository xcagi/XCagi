from datetime import UTC, datetime

import pytest

from modstore_server.reconciliation_host_activity import host_activity_totals, order_cents

START = datetime(2026, 1, 1)
END = datetime(2026, 2, 1)


def receipt(*events):
    return {"period_start": START.replace(tzinfo=UTC).isoformat(),
            "period_end": END.replace(tzinfo=UTC).isoformat(), "activity": list(events)}


def event(number="HOST-1", source="TRADE-1", amount=1234, kind="payment_observed"):
    return {"kind": kind, "out_trade_no": number, "source_id": source,
            "amount_cents": amount, "occurred_at": "2026-01-15T12:00:00+00:00"}


def market(number="HOST-1", trade="TRADE-1", amount="12.34"):
    return {"out_trade_no": number, "trade_no": trade, "total_amount": amount}


def test_empty_host_is_explicit_zero():
    full, extra = host_activity_totals(receipt(), START, END, [], [])
    assert full == extra == dict(total_orders=0, gmv_cents=0, refunds_count=0, refunds_cents=0)


def test_independent_host_payment_and_market_order():
    full, extra = host_activity_totals(receipt(event()), START, END,
                                      [market("MARKET-1", "MTRADE", "10.00")], [])
    assert full == extra
    assert extra["total_orders"] == 1 and extra["gmv_cents"] == 1234


def test_same_order_counted_once():
    full, extra = host_activity_totals(receipt(event()), START, END, [market()], [])
    assert full["gmv_cents"] == 1234 and extra["gmv_cents"] == 0
    assert extra["total_orders"] == 0


def test_host_partial_refunds_group_by_order():
    snap = receipt(event(source="R1", amount=200, kind="refund_confirmed"),
                   event(source="R2", amount=300, kind="refund_confirmed"))
    full, extra = host_activity_totals(snap, START, END, [], [])
    assert full == extra and full["refunds_count"] == 1 and full["refunds_cents"] == 500


def test_overlapping_full_refund_counted_once():
    snap = receipt(event(source="R1", kind="refund_confirmed"))
    full, extra = host_activity_totals(snap, START, END, [], [market()])
    assert full["refunds_cents"] == 1234 and extra["refunds_cents"] == 0


@pytest.mark.parametrize("snapshot", [
    {}, receipt(event(amount=True)), receipt(event(amount=-1)),
    receipt(event(), event()), receipt(event(kind="unrecognized")),
    receipt({**event(), "occurred_at": "2026-02-01T00:00:00Z"}),
    {**receipt(event()), "period_end": "2026-03-01T00:00:00Z"},
    receipt(event(source="R1", kind="refund_confirmed"), event(source="R1", kind="refund_confirmed")),
])
def test_invalid_host_evidence_fails(snapshot):
    with pytest.raises(ValueError):
        host_activity_totals(snapshot, START, END, [], [])


@pytest.mark.parametrize("row", [market(amount="12.33"), market(trade="OTHER"), market(number="OTHER")])
def test_conflicting_payment_evidence_fails(row):
    with pytest.raises(ValueError):
        host_activity_totals(receipt(event()), START, END, [row], [])


def test_conflicting_refund_evidence_fails():
    with pytest.raises(ValueError):
        host_activity_totals(receipt(event(source="R1", amount=500, kind="refund_confirmed")),
                             START, END, [], [market()])


@pytest.mark.parametrize("amount", ["0.001", "NaN", "Infinity", "-1", None])
def test_invalid_market_cents_fail(amount):
    with pytest.raises(ValueError):
        order_cents(market(amount=amount))
