# mypy: disable-error-code="valid-type, attr-defined, no-any-return"
"""客服/CRM 服务间支付查询：统一走 Java SoT 或 Python JSON（与 PAYMENT_BACKEND 一致）。"""

from __future__ import annotations

import logging
import os
from decimal import Decimal, InvalidOperation
from typing import Any, Optional

import httpx

from modstore_server import payment_orders
from modstore_server.application.payment_gateway import PaymentGatewayService
from modstore_server.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)


def _internal_api_key() -> str:
    return (
        os.environ.get("XCAGI_MARKET_INTERNAL_API_KEY")
        or os.environ.get("XCAGI_CS_INTAKE_LINK_SECRET")
        or os.environ.get("MODSTORE_INTERNAL_API_KEY")
        or ""
    ).strip()


def _amount_to_cents(raw: Any) -> Optional[int]:
    if raw is None:
        return None
    try:
        yuan = Decimal(str(raw).strip().replace(",", ""))
        return int((yuan * 100).quantize(Decimal("1")))
    except (InvalidOperation, ValueError):
        return None


def fetch_user_orders_for_cs(
    market_user_id: int,
    *,
    status: Optional[str] = "paid",
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """按 market user_id 拉取订单列表（Java PostgreSQL 或本地 JSON）。"""
    uid = int(market_user_id)
    gw = PaymentGatewayService()
    if gw.backend == "java":
        key = _internal_api_key()
        if not key:
            return {
                "ok": False,
                "message": "internal api key not configured",
                "orders": [],
                "total": 0,
                "source": "java_postgresql",
            }
        params: dict[str, Any] = {"user_id": uid, "limit": limit, "offset": offset}
        if status:
            params["status"] = status
        url = f"{gw.target_base_url()}/api/internal/payment/user-orders"
        try:
            with httpx.Client(timeout=httpx.Timeout(10.0, connect=5.0)) as client:
                resp = client.get(
                    url,
                    params=params,
                    headers={"X-Internal-Api-Key": key},
                )
            if resp.status_code >= 400:
                return {
                    "ok": False,
                    "message": f"java payment {resp.status_code}: {resp.text[:200]}",
                    "orders": [],
                    "total": 0,
                    "source": "java_postgresql",
                }
            data = resp.json()
            if not isinstance(data, dict):
                return {
                    "ok": False,
                    "message": "invalid java response",
                    "orders": [],
                    "total": 0,
                }
            return {
                "ok": bool(data.get("ok", True)),
                "orders": list(data.get("orders") or []),
                "total": int(data.get("total") or 0),
                "source": "java_postgresql",
            }
        except RECOVERABLE_ERRORS as exc:
            logger.exception("fetch_user_orders_for_cs java failed uid=%s", uid)
            return {
                "ok": False,
                "message": str(exc)[:300],
                "orders": [],
                "total": 0,
                "source": "java_postgresql",
            }

    rows, total = payment_orders.list_orders(
        user_id=uid,
        status=status,
        limit=limit,
        offset=offset,
    )
    return {
        "ok": True,
        "orders": rows,
        "total": total,
        "source": "python_json",
    }


async def create_custom_delivery_payment_order(
    market_user_id: int,
    *,
    ticket_no: str,
    subject: str,
    total_amount: str,
    pay_channel: str = "alipay",
) -> dict[str, Any]:
    """Create a provider order after the delivery service validates the quote."""
    gw = PaymentGatewayService()
    if gw.backend != "java":
        return {
            "ok": False,
            "message": "定制交付收款只能由 Java + PostgreSQL 支付单一真实源创建",
            "source": "python_json",
        }
    key = _internal_api_key()
    if not key:
        return {
            "ok": False,
            "message": "internal api key not configured",
            "source": "java_postgresql",
        }
    url = f"{gw.target_base_url()}/api/internal/payment/custom-delivery-checkout"
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=5.0)) as client:
            response = await client.post(
                url,
                json={
                    "user_id": int(market_user_id),
                    "ticket_no": ticket_no,
                    "subject": subject,
                    "total_amount": total_amount,
                    "pay_channel": pay_channel,
                },
                headers={"X-Internal-Api-Key": key},
            )
        if response.status_code >= 400:
            return {
                "ok": False,
                "message": f"java payment {response.status_code}: {response.text[:300]}",
                "source": "java_postgresql",
            }
        data = response.json()
        if not isinstance(data, dict):
            return {
                "ok": False,
                "message": "invalid java payment response",
                "source": "java_postgresql",
            }
        return data
    except RECOVERABLE_ERRORS as exc:
        logger.exception(
            "create_custom_delivery_payment_order failed uid=%s ticket=%s",
            market_user_id,
            ticket_no,
        )
        return {
            "ok": False,
            "message": str(exc)[:300],
            "source": "java_postgresql",
        }


def find_matching_paid_order(
    market_user_id: int,
    *,
    expected_out_trade_no: str = "",
    min_amount_cents: Optional[int] = None,
    amount_tolerance_cents: int = 1,
) -> Optional[dict[str, Any]]:
    """在权威订单库中查找已支付订单（按单号或金额匹配）。"""
    out_no = (expected_out_trade_no or "").strip()
    if out_no:
        gw = PaymentGatewayService()
        if gw.backend == "java":
            summary = fetch_user_orders_for_cs(market_user_id, status=None, limit=100)
            if summary.get("ok") is not True:
                return None
            matches = [
                r
                for r in summary["orders"]
                if isinstance(r, dict) and r.get("out_trade_no") == out_no
            ]
            if len(matches) != 1 or matches[0].get("status") != "paid":
                return None
            row = matches[0]
            if row.get("order_kind") == "custom_delivery" and (
                str(row.get("user_id")) != str(market_user_id)
                or not {"refund_status", "refunded_amount"} <= row.keys()
            ):
                return None
            return row
        else:
            doc = payment_orders.find(out_no)
            if doc and str(doc.get("status") or "") == "paid":
                if str(doc.get("user_id")) == str(market_user_id):
                    return doc
        return None

    summary = fetch_user_orders_for_cs(market_user_id, status="paid", limit=50)
    if not summary.get("ok"):
        return None
    candidates = list(summary.get("orders") or [])
    if min_amount_cents is None:
        return candidates[0] if candidates else None

    target = int(min_amount_cents)
    tol = max(0, int(amount_tolerance_cents))
    for row in candidates:
        cents = _amount_to_cents(row.get("total_amount"))
        if cents is not None and abs(cents - target) <= tol:
            return row
    return None


def payment_summary_for_cs(
    market_user_id: int,
    *,
    min_amount_cents: Optional[int] = None,
    expected_out_trade_no: str = "",
) -> dict[str, Any]:
    """供 FHD 客服到款核对的聚合结果。"""
    match = find_matching_paid_order(
        market_user_id,
        expected_out_trade_no=expected_out_trade_no,
        min_amount_cents=min_amount_cents,
    )
    from modstore_server.customer_delivery_quote_policy import refund_clear

    paid_list = fetch_user_orders_for_cs(market_user_id, status="paid", limit=20)
    verified = bool(
        match and expected_out_trade_no and match.get("out_trade_no") == expected_out_trade_no
        and str(match.get("user_id")) == str(market_user_id) and match.get("status") == "paid"
        and {"refund_status", "refunded_amount"} <= match.keys() and refund_clear(match)
        and (min_amount_cents is None or _amount_to_cents(match.get("total_amount")) == min_amount_cents)
    )
    return {
        "ok": True,
        "source": paid_list.get("source") or "unknown",
        "paid_orders": paid_list.get("orders") or [],
        "paid_total": paid_list.get("total") or 0,
        "matched_order": match,
        "payment_verified": verified,
    }
