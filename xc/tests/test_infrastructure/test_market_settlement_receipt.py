"""Market settlement must not authorize a debit from an incomplete receipt."""

from unittest.mock import patch

import pytest

from app.infrastructure.billing import model_usage as mu

GOOD = {
    "ok": True,
    "hold": {
        "hold_no": "H123",
        "request_id": "k1",
        "status": "settled",
        "amount": "0.10",
        "preauth_transaction_id": 9,
        "settled_amount": "0.10",
    },
}


@pytest.mark.parametrize(
    "response",
    [
        None,
        {},
        {"ok": True},
        {"balance": "90.00"},
        {"ok": True, "hold": []},
        {"ok": True, "hold": {}},
        {**GOOD, "ok": 1},
        *[
            {"ok": True, "hold": {**GOOD["hold"], field: value}}
            for field, value in [
                ("hold_no", "other"),
                ("request_id", "other"),
                ("request_id", None),
                ("status", "held"),
                ("status", "released"),
                ("settled_amount", "NaN"),
                ("settled_amount", "Infinity"),
                ("settled_amount", "0.11"),
                ("settled_amount", "0.101"),
                ("settled_amount", None),
                ("settled_amount", True),
            ]
        ],
    ],
)
def test_incomplete_settlement_receipt_remains_unknown(response, monkeypatch):
    monkeypatch.setenv("MODEL_USAGE_MARKET_AUTH_TOKEN", "test-token")
    monkeypatch.setenv("MODEL_USAGE_MARKET_YUAN_PER_COST_UNIT", "0.01")
    monkeypatch.setenv("MODEL_USAGE_MARKET_MIN_CHARGE", "0.01")
    with patch.object(
        mu,
        "_market_post_json",
        side_effect=[
            ({"ok": True, "hold": {**GOOD["hold"], "status": "held"}}, None),
            (response, None),
        ],
    ) as post:
        status, info = mu._apply_market_wallet_debit(
            user_id="u1", provider="p", model="m", cost_units=10, usage_key="k1"
        )
    assert status == "market_debit_failed"
    assert info["outcome_unknown"] is True
    assert info["hold_no"] == "H123"
    assert post.call_args.kwargs["payload"]["idempotency_key"] == "k1:settle"


@pytest.mark.parametrize("amount", ["0.10", 0.1, "0.100"])
def test_matching_settlement_receipt_can_complete(amount, monkeypatch):
    monkeypatch.setenv("MODEL_USAGE_MARKET_AUTH_TOKEN", "test-token")
    monkeypatch.setenv("MODEL_USAGE_MARKET_YUAN_PER_COST_UNIT", "0.01")
    monkeypatch.setenv("MODEL_USAGE_MARKET_MIN_CHARGE", "0.01")
    monkeypatch.setattr(
        "app.infrastructure.billing.model_usage_market._market_request_json",
        lambda *_args, **_kwargs: (GOOD, None),
    )
    with patch.object(
        mu,
        "_market_post_json",
        side_effect=[
            ({"ok": True, "hold": {**GOOD["hold"], "status": "held"}}, None),
            ({"ok": True, "hold": {**GOOD["hold"], "settled_amount": amount}}, None),
        ],
    ):
        status, info = mu._apply_market_wallet_debit(
            user_id="u1", provider="p", model="m", cost_units=10, usage_key="k1"
        )
    assert status == "debited"
    assert info["hold_no"] == "H123"
