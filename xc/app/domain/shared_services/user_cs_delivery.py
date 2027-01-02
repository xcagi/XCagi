"""内部客服：交付计划、到款核对与进度通知。"""

from __future__ import annotations

import httpx
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from app.utils.operational_errors import RECOVERABLE_ERRORS


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def ensure_delivery_on_doc(doc: dict[str, Any]) -> dict[str, Any]:
    doc = dict(doc)
    raw_delivery = doc.get("delivery")
    delivery: dict[str, Any] = raw_delivery if isinstance(raw_delivery, dict) else {}
    delivery.setdefault("milestones", [])
    delivery.setdefault("status", "planned")
    doc["delivery"] = delivery
    payment = doc.get("payment") if isinstance(doc.get("payment"), dict) else {}
    doc["payment"] = payment
    invoice = doc.get("invoice") if isinstance(doc.get("invoice"), dict) else {}
    doc["invoice"] = invoice
    return doc


def update_delivery_plan(
    doc: dict[str, Any],
    *,
    expected_delivery_at: str = "",
    milestones: list[dict[str, Any]] | None = None,
    start_delivery: bool = False,
) -> dict[str, Any]:
    doc = ensure_delivery_on_doc(doc)
    delivery = dict(doc["delivery"])
    expected = str(expected_delivery_at or "").strip()
    if expected:
        delivery["expected_delivery_at"] = expected
    if milestones is not None:
        delivery["milestones"] = milestones
    if start_delivery:
        delivery["status"] = "in_progress"
        delivery["started_at"] = delivery.get("started_at") or _now_iso()
    delivery["updated_at"] = _now_iso()
    doc["delivery"] = delivery
    return doc


def apply_contract_snapshot_to_doc(doc: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    doc = dict(doc)
    fields = dict(doc.get("contract_fields") or {})
    fields.update({k: str(v) for k, v in values.items() if v is not None})
    raw_amount = values.get("total_amount_number")
    if doc.get("payment"):
        previous = dict(doc.get("payment") or {})
        if previous.get("status") == "paid" and any(
            key in values and str(values[key]) != str((doc.get("contract_fields") or {}).get(key))
            for key in ("expected_out_trade_no", "out_trade_no", "total_amount_number", "currency")
        ):
            previous.update(status="review_required", confirmed_at=None)
            doc["payment"] = previous
    if raw_amount is not None:
        payment = dict(doc.get("payment") or {})
        try:
            amount = Decimal(str(raw_amount).strip().replace(",", ""))
            if not amount.is_finite() or amount < 0 or amount != amount.quantize(Decimal(".01")):
                raise ValueError("合同金额无效")
            payment["contract_amount_cents"] = int(amount * 100)
        except InvalidOperation as exc:
            raise ValueError("合同金额无效") from exc
        doc["payment"] = payment
    doc["contract_fields"] = fields
    return doc


def build_delivery_progress_message(doc: dict[str, Any], *, client_name: str = "") -> str:
    delivery = doc.get("delivery") if isinstance(doc.get("delivery"), dict) else {}
    client = client_name or str(doc.get("erp_customer_name") or doc.get("username") or "客户")
    if not isinstance(delivery, dict):
        delivery = {}
    status = str(delivery.get("status") or "planned")
    expected = str(delivery.get("expected_delivery_at") or "").strip()
    lines = [f"【交付进度】{client}", f"当前状态：{status}"]
    if expected:
        lines.append(f"预计交付：{expected[:10]}")
    milestones = delivery.get("milestones") if isinstance(delivery.get("milestones"), list) else []
    done = sum(1 for m in (milestones or []) if isinstance(m, dict) and m.get("done"))
    if milestones:
        lines.append(f"里程碑：{done}/{len(milestones)} 已完成")
    return "\n".join(lines)


def try_confirm_payment_and_invoice(
    market_user_id: int,
    doc: dict[str, Any],
    *,
    message_texts: list[str] | None = None,
    force: bool = False,
    payment_reference: str = "",
) -> dict[str, Any]:
    doc = ensure_delivery_on_doc(doc)
    payment = dict(doc.get("payment") or {})
    fields = doc.get("contract_fields") or {}
    ref = str(fields.get("expected_out_trade_no") or fields.get("out_trade_no") or "").strip()
    cents = payment.get("contract_amount_cents")
    outcome = {"payment_detected": False, "invoice_created": False, "payment": payment,
               "invoice": doc.get("invoice"), "market_payment": None, "error": ""}
    if (not ref or type(cents) is not int or cents <= 0 or doc.get("market_user_id") != market_user_id
            or not doc.get("crm_opportunity_id")
            or (fields.get("out_trade_no") and fields["out_trade_no"] != ref)):
        if payment.get("status") == "paid":
            payment.update(status="review_required", confirmed_at=None)
        outcome["error"] = "缺少原客户合同订单或应收金额"
        return outcome
    if payment_reference.strip() and payment_reference.strip() != ref:
        outcome["error"] = "请核对原合同订单"
        return outcome
    try:
        row = _paid_order(market_user_id, ref)
        if (not isinstance(row, dict) or row.get("out_trade_no") != ref
                or str(row.get("user_id")) != str(market_user_id)
                or row.get("order_kind") != "custom_delivery" or row.get("status") != "paid"
                or row.get("currency", "CNY") != "CNY" or fields.get("currency", "CNY") != "CNY"
                or row.get("refunded", False) is not False or row.get("refund_status") not in ("none", "rejected")
                or Decimal(str(row.get("refunded_amount"))) != 0
                or Decimal(str(row.get("total_amount"))) != Decimal(cents).scaleb(-2)):
            raise ValueError("未取得同单足额付款凭据")
        if Decimal(str(fields.get("total_amount_number", "")).replace(",", "")) != Decimal(cents).scaleb(-2):
            raise ValueError("合同金额已变化")
        original = payment.get("reference")
        if (original and original != ref) or (doc.get("invoice") and doc["invoice"].get("payment_reference") != ref):
            raise ValueError("历史收款或发票需要复核")
        from app.domain.shared_services.tax_invoice_provider import issue_crm_invoice_for_pipeline

        payment.update(status="paid", reference=ref, confirmed_at=payment.get("confirmed_at") or _now_iso())
        invoice = issue_crm_invoice_for_pipeline({**doc, "payment": payment})["invoice"]
        outcome.update(payment_detected=True, invoice=invoice, invoice_created=not doc.get("invoice"),
                       market_payment={"out_trade_no": ref, "amount_cents": cents})
    except (InvalidOperation, *RECOVERABLE_ERRORS):
        payment.update(status="review_required", confirmed_at=None)
        outcome["error"] = "无法核实客户、原订单、金额、退款或发票，暂停交付"
    return outcome


def _paid_order(uid, ref):
    from app.application.modstore_local_client import internal_auth_headers, modstore_base_url

    headers = internal_auth_headers()
    if not headers:
        return None
    response = httpx.get(
        f"{modstore_base_url()}/api/internal/payment/summary", headers=headers,
        params={"market_user_id": uid, "expected_out_trade_no": ref}, timeout=8, trust_env=False,
    )
    response.raise_for_status()
    data = response.json()
    if isinstance(data, dict) and data.get("ok") is True and data.get("payment_verified") is True:
        return data.get("matched_order")
    return None
