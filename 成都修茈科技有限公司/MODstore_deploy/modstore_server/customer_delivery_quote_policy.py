"""Server-owned pricing bounds for the original private-delivery quote.

No policy is installed by default. An owner-operated service can configure it
without supplying pricing rates or discount limits to the caller or customer.
The effort is an estimate, not realized cost. Official marketplace items are
purchased separately via their existing signed SKU checkout; never bill them
twice through the customization fee.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime, timedelta
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from typing import Any

_CENT = Decimal("0.01")
_BPS = Decimal(10000)


def _money(value: Any) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError("invalid amount") from exc
    if not result.is_finite() or result < 0 or result > 100000000:
        raise ValueError("invalid amount")
    return result


def refund_clear(order):
    try:
        return (
            order.get("refunded", False) is False
            and order.get("refund_status", "none") in ("none", "rejected")
            and _money(order.get("refunded_amount", 0)) == 0
        )
    except ValueError:
        return False


def verified_delivery_amount(
    order, quote, user_id, reference, *, versioned=False, payment=None
) -> float:
    """Legacy lookups may omit identity fields, but must never contradict the lookup."""
    if not isinstance(order, dict) or order.get("order_kind") != "custom_delivery":
        raise ValueError("非定制交付订单")
    amount = _money(order.get("total_amount"))
    currency = str(quote.get("currency") or "CNY").upper()
    if (
        order.get("status", "paid") != "paid"
        or not refund_clear(order)
        or quote.get("status") != "accepted"
        or str(order.get("user_id", None if versioned else user_id)) != str(user_id)
        or order.get("out_trade_no", None if versioned else reference) != reference
        or (
            payment
            and payment.get("provider_trade_no")
            and payment["provider_trade_no"]
            != (order.get("provider_trade_no") or order.get("trade_no"))
        )
        or amount <= 0
        or amount != amount.quantize(_CENT)
        or amount != _money(quote.get("amount"))
        or str(order.get("currency") or "CNY").upper() != currency
    ):
        raise ValueError("支付金额或币种与报价不符")
    return float(amount)


def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def scope_digest(ticket: Any, evidence: dict[str, Any]) -> str:
    return _digest(
        {
            "owner": int(ticket.user_id),
            "ticket": int(ticket.id),
            **(
                {"prospect": evidence["prospect_binding"]}
                if evidence.get("prospect_binding")
                else {}
            ),
            "scope": {
                key: evidence.get(key)
                for key in (
                    "kind",
                    "title",
                    "requirements",
                    "acceptance_criteria",
                    "suggested_id",
                    "source_mode",
                )
            },
        }
    )


def load_company_quote_policy() -> dict[str, Any]:
    """Explicit company-owned deployment setting, never supplied by an AI caller."""
    try:
        policy = json.loads(os.environ.get("MODSTORE_CUSTOM_DELIVERY_QUOTE_POLICY", ""))
    except (ValueError, TypeError) as exc:
        raise ValueError("公司定制报价权限未配置") from exc
    required = {
        "version",
        "authorized_market_admin_ids",
        "labor_per_day_cny",
        "provider",
        "model",
        "target_margin_bps",
        "minimum_margin_bps",
        "maximum_discount_bps",
        "max_days",
        "max_input_k",
        "max_output_k",
        "max_quote_cny",
        "valid_hours",
    }
    if not isinstance(policy, dict) or set(policy) - {"autonomous_employee"} != required:
        raise ValueError("公司定制报价权限未配置或不完整")
    if "autonomous_employee" in policy and policy["autonomous_employee"] != "uncapped_v1":
        raise ValueError("自主报价授权无效")
    for key in ("version", "provider", "model"):
        if not isinstance(policy[key], str) or not policy[key].strip():
            raise ValueError("公司定制报价权限无效")
    for key in (
        "target_margin_bps",
        "minimum_margin_bps",
        "maximum_discount_bps",
        "max_days",
        "max_input_k",
        "max_output_k",
        "valid_hours",
    ):
        if type(policy[key]) is not int or policy[key] < 0:
            raise ValueError("公司定制报价权限无效")
    allowed = policy["authorized_market_admin_ids"]
    if (
        not isinstance(allowed, list)
        or not 1 <= len(allowed) <= 100
        or any(type(uid) is not int or uid <= 0 for uid in allowed)
    ):
        raise ValueError("公司定制报价授权身份未配置")
    if not (
        0 <= policy["minimum_margin_bps"] <= policy["target_margin_bps"] < 10000
        and 0 <= policy["maximum_discount_bps"] < 10000
        and 1 <= policy["max_days"] <= 365
        and 1 <= policy["max_input_k"] <= 1000000
        and 1 <= policy["max_output_k"] <= 1000000
        and 1 <= policy["valid_hours"] <= 720
        and _money(policy["labor_per_day_cny"]) > 0
        and _money(policy["max_quote_cny"]) > 0
    ):
        raise ValueError("公司定制报价权限无效")
    return policy


def governed_quote(
    db: Any,
    ticket: Any,
    evidence: dict[str, Any],
    *,
    actor_market_user_id: int | None,
    revision: int,
    days: int,
    input_k: int,
    output_k: int,
    requested_amount: str | None,
    now: datetime,
    original: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return only customer-facing terms; do not expose cost, margin or floor."""
    from modstore_server.models import AiModelPrice

    policy = load_company_quote_policy()
    employee = evidence.get("kind") == "employee"
    flexible = employee and policy.get("autonomous_employee") == "uncapped_v1"
    if employee and policy["minimum_margin_bps"] < 1000:
        raise ValueError("员工定制最低毛利率为 10%")
    if flexible and (policy["maximum_discount_bps"] != 600 or policy["valid_hours"] != 72):
        raise ValueError("员工报价策略与公司批准范围不一致")
    if actor_market_user_id is None:
        if (
            not policy.get("autonomous_employee")
            or evidence.get("kind") != "employee"
            or not evidence.get("source_customer_message")
        ):
            raise ValueError("未授权自主员工报价")
    elif actor_market_user_id not in policy["authorized_market_admin_ids"]:
        raise ValueError("当前管理账号未获公司定制报价授权")
    for value, upper in (
        (days, policy["max_days"]),
        (input_k, policy["max_input_k"]),
        (output_k, policy["max_output_k"]),
    ):
        if type(value) is not int or not 1 <= value <= upper:
            raise ValueError("定制工作量超出授权范围或尚未核实")
    rate = (
        db.query(AiModelPrice)
        .filter_by(provider=policy["provider"], model=policy["model"], enabled=True)
        .first()
    )
    if (
        rate is None
        or rate.official_input_price_per_1k is None
        or rate.official_output_price_per_1k is None
        or not rate.official_source
        or rate.official_synced_at is None
    ):
        raise ValueError("模型官方成本尚未核实")
    synced_at = rate.official_synced_at
    if synced_at.tzinfo is None:
        synced_at = synced_at.replace(tzinfo=UTC)
    if not timedelta(0) <= now - synced_at <= timedelta(days=30):
        raise ValueError("模型官方成本已过期或时间无效")
    cost = (
        _money(policy["labor_per_day_cny"]) * days
        + _money(rate.official_input_price_per_1k) * input_k
        + _money(rate.official_output_price_per_1k) * output_k
    )
    target = (cost / (Decimal(1) - Decimal(policy["target_margin_bps"]) / _BPS)).quantize(
        _CENT, rounding=ROUND_CEILING
    )
    minimum = Decimal("999") if employee else Decimal(0)
    target = max(minimum, target)
    margin_floor = cost / (Decimal(1) - Decimal(policy["minimum_margin_bps"]) / _BPS)
    discount_floor = target * (Decimal(1) - Decimal(policy["maximum_discount_bps"]) / _BPS)
    floor = max(minimum, margin_floor, discount_floor).quantize(_CENT, rounding=ROUND_CEILING)
    amount = target if requested_amount is None else _money(requested_amount)
    if original is not None:
        if original["pricing_policy_version"] != policy["version"] or target != _money(
            original["amount"]
        ):
            raise ValueError("原报价成本或策略已变更")
        amount = max(floor, min(amount, target))
    _money(amount)  # Keep the shared payment representation valid.
    if (
        amount <= 0
        or amount != amount.quantize(_CENT)
        or amount < floor
        or (not flexible and (amount > target or amount > _money(policy["max_quote_cny"])))
    ):
        raise ValueError("本次报价超出公司授权范围，需要负责人决定")
    quote = {
        "status": "sent",
        "quote_no": f"{ticket.ticket_no}-Q{revision}",
        "amount": float(amount),
        "currency": "CNY",
        "valid_until": (now + timedelta(hours=policy["valid_hours"])).isoformat(),
        "revision": revision,
        "pricing_policy_version": policy["version"],
        "scope_sha256": scope_digest(ticket, evidence),
        "note": "仅本次定制开发费；现有模块商品按原市场授权和价格另行购买。",
        "updated_at": now.isoformat(),
    }
    quote["terms_sha256"] = quote_digest(quote)
    return quote


def quote_digest(quote: dict[str, Any]) -> str:
    return _digest(
        {
            key: quote.get(key)
            for key in (
                "quote_no",
                "amount",
                "currency",
                "valid_until",
                "revision",
                "pricing_policy_version",
                "scope_sha256",
                "note",
            )
        }
    )


def current_quote_terms(ticket: Any, evidence: dict[str, Any], quote: dict[str, Any]) -> bool:
    return bool(
        type(quote.get("revision")) is int
        and quote["revision"] > 0
        and quote.get("scope_sha256") == scope_digest(ticket, evidence)
        and quote.get("terms_sha256") == quote_digest(quote)
    )


def unexpired(quote: dict[str, Any], now: datetime) -> bool:
    try:
        value = datetime.fromisoformat(str(quote["valid_until"]))
        return value.tzinfo is not None and now <= value
    except (ValueError, TypeError, KeyError):
        return False


def confirmed_quote(ticket: Any, evidence: dict[str, Any], quote: dict[str, Any]) -> bool:
    return bool(
        quote.get("status") == "accepted"
        and current_quote_terms(ticket, evidence, quote)
        and quote.get("accepted_by") == int(ticket.user_id)
        and quote.get("accepted_terms_sha256") == quote.get("terms_sha256")
    )


def payment_locked(evidence: dict[str, Any], crm: dict[str, Any]) -> bool:
    payment = crm["payment"]
    return bool(
        evidence.get("quote_checkout_claim")
        or evidence.get("payment_attempts")
        or evidence.get("delivery_generation")
        or evidence.get("runs")
        or payment.get("reference")
        or payment.get("status") != "unpaid"
    )


GOVERNED_QUOTE_SCHEMA = "company_quote_v1"


def company_quote_policy_configured() -> bool:
    # Even malformed nonempty configuration selects the fail-closed new workflow.
    return bool(os.environ.get("MODSTORE_CUSTOM_DELIVERY_QUOTE_POLICY", "").strip())


def governed_quote_required(evidence: dict[str, Any], quote: dict[str, Any]) -> bool:
    """Persistent server-created classification; later config removal cannot undo it."""
    terms = evidence.get("delivery_terms")
    return bool(
        isinstance(terms, dict)
        and terms.get("quote_governance") == GOVERNED_QUOTE_SCHEMA
        or evidence.get("source_customer_message")
        or "revision" in quote
    )


def governed_payment_matches(
    evidence: dict[str, Any], quote: dict[str, Any], payment: dict[str, Any]
) -> bool:
    """Only a reconciled exact quote/checkout can unlock the original delivery gate."""
    claim = evidence.get("quote_checkout_claim")
    try:
        return bool(
            type(quote.get("revision")) is int
            and quote["revision"] > 0
            and quote.get("status") == "accepted"
            and type(quote.get("accepted_by")) is int
            and quote["accepted_by"] > 0
            and quote.get("terms_sha256") == quote_digest(quote)
            and quote.get("accepted_terms_sha256") == quote["terms_sha256"]
            and isinstance(claim, dict)
            and claim.get("revision") == quote["revision"]
            and claim.get("terms_sha256") == quote["terms_sha256"]
            and claim.get("order_no")
            and claim["order_no"] == payment.get("reference")
            and payment.get("status") == "paid"
            and payment.get("quote_revision") == quote["revision"]
            and payment.get("quote_terms_sha256") == quote["terms_sha256"]
            and payment.get("verified_source")
            and _money(payment.get("amount_paid")) == _money(quote.get("amount")) > 0
            and payment.get("currency") == quote.get("currency")
        )
    except (KeyError, ValueError, TypeError):
        return False
