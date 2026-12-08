"""Sales payload validation must reject malformed inputs before opening a transaction."""

from decimal import localcontext
from unittest.mock import Mock

import pytest

from app.application.sales.validation import validate_arithmetic
from app.application.sales_app_service import SalesAppService
from app.infrastructure.tenant_scope import tenant_scope


def _payload():
    return {
        "idempotency_key": "sales-validation-negative",
        "order": {
            "customer_id": 1,
            "currency": "CNY",
            "total_amount": 1000,
            "items": [
                {
                    "product_id": 1,
                    "quantity": 10,
                    "unit_price": 100,
                    "line_total": 1000,
                    "unit": "个",
                }
            ],
        },
        "fulfillment": {"requested": True, "quantity": 10, "unit": "个"},
        "invoice": {"requested": True, "amount": 1000, "currency": "CNY"},
        "payment_allocation": {"requested": False},
    }


def _assert_rejected_before_transaction(payload, monkeypatch):
    db = Mock(side_effect=AssertionError("invalid payload must not open a transaction"))
    monkeypatch.setattr("app.application.sales_app_service.get_db", db)
    with tenant_scope(1):
        result = SalesAppService().execute_closed_loop(payload)
    assert result["success"] is False
    assert result["error_code"] == "INVALID_CLOSED_LOOP_PAYLOAD"
    assert result["failed_step"] == "validation"
    db.assert_not_called()


@pytest.mark.parametrize("unit", [[], {}, ["个"], {"unit": "个"}, None, "", "吨", 1, True])
def test_invalid_fulfillment_unit_is_structured_failure(unit, monkeypatch):
    payload = _payload()
    payload["fulfillment"]["unit"] = unit
    _assert_rejected_before_transaction(payload, monkeypatch)


@pytest.mark.parametrize("field", ["quantity", "unit_price"])
def test_finite_decimal_overflow_is_structured_failure(field, monkeypatch):
    payload = _payload()
    payload["order"]["items"][0][field] = "1e999999"
    with localcontext() as context:
        context.Emax = 999999
        _assert_rejected_before_transaction(payload, monkeypatch)


def test_valid_arithmetic():
    assert validate_arithmetic(_payload()) is None


def test_fractional_arithmetic():
    payload = _payload()
    payload["order"]["items"][0].update(quantity="2.5", unit_price="4.20", line_total="10.50")
    payload["order"]["total_amount"] = "10.50"
    payload["fulfillment"]["quantity"] = "2.5"
    payload["invoice"]["amount"] = "10.50"
    assert validate_arithmetic(payload) is None


def test_partial_delivery_arithmetic():
    payload = _payload()
    payload["fulfillment"].update(quantity=5, line_quantities=[5])
    payload["invoice"]["requested"] = False
    assert validate_arithmetic(payload) is None
