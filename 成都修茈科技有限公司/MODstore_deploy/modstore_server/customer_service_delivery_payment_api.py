# mypy: disable-error-code="arg-type, assignment, index, union-attr"
"""Customer-owned checkout and authoritative payment reconciliation for custom delivery."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from modstore_server.api.deps import get_current_user, get_db
from modstore_server.customer_delivery_quote_policy import (
    confirmed_quote,
    governed_payment_matches,
    governed_quote_required,
    unexpired,
    verified_delivery_amount,
)
from modstore_server.customer_delivery_workbench_start import (
    _paid_delivery_generation,
    _save_delivery_evidence,
    _ticket_revision,
    persist_delivery_update,
    recover_paid_delivery_start,
)
from modstore_server.customer_service_api_helpers import (
    visible_ticket_or_404 as _visible_ticket_or_404,
)
from modstore_server.customer_service_delivery_models import (
    CustomDeliveryPaymentCheckoutBody,
    custom_delivery_crm,
    custom_delivery_evidence,
    custom_delivery_pricing_mode,
)
from modstore_server.customer_service_orchestrator import audit
from modstore_server.enterprise_solution_api import check_delivery_binding
from modstore_server.models import User
from modstore_server.models_cs import CustomerServiceTicket
from modstore_server.payment_cs_internal import (
    create_custom_delivery_payment_order,
    find_matching_paid_order,
)

router: APIRouter = APIRouter()
_get_current_user = get_current_user
_custom_delivery_evidence = custom_delivery_evidence


def require_current_settlement(db, ticket, evidence):
    """Re-read the dedicated order at release time, including after a prior paid receipt."""
    if custom_delivery_pricing_mode(evidence) != "post_delivery_addon":
        return
    crm = custom_delivery_crm(evidence)
    quote, payment = crm["quote"], crm["payment"]
    number = payment.get("reference")
    governed = governed_quote_required(evidence, quote)
    if (
        not number
        or payment.get("status") != "paid"
        or (
            governed
            and (
                not confirmed_quote(ticket, evidence, quote)
                or not governed_payment_matches(evidence, quote, payment)
            )
        )
    ):
        raise HTTPException(409, "原工单报价或付款尚未确认")
    check_delivery_binding(db, ticket, evidence)
    order = find_matching_paid_order(ticket.user_id, expected_out_trade_no=number)
    try:
        actual = verified_delivery_amount(
            order, quote, ticket.user_id, number, versioned=governed, payment=payment
        )
        if actual != payment.get("amount_paid"):
            raise ValueError
    except ValueError as exc:
        raise HTTPException(409, "原订单收款或退款状态待核实，暂停交付") from exc


async def reconcile_custom_delivery_payment(db: Session, ticket: CustomerServiceTicket) -> bool:
    """Turn a paid dedicated order into commerce proof and start production."""
    evidence = _custom_delivery_evidence(ticket)
    if custom_delivery_pricing_mode(evidence) != "post_delivery_addon":
        return False
    crm = custom_delivery_crm(evidence)
    payment = crm["payment"]
    if str(payment.get("status") or "") == "refunded":
        return False
    quote = crm["quote"]
    versioned = governed_quote_required(evidence, quote)
    claim = evidence.get("quote_checkout_claim")
    if versioned and (
        not confirmed_quote(ticket, evidence, quote)
        or not isinstance(claim, dict)
        or claim.get("terms_sha256") != quote.get("terms_sha256")
        or claim.get("revision") != quote.get("revision")
        or claim.get("order_no") != payment.get("reference")
        or not claim.get("order_no")
    ):
        return False
    if str(payment.get("status") or "") == "paid":
        if evidence.get("runs") or evidence.get("delivery_generation") != _paid_delivery_generation(
            ticket, evidence
        ):
            return False
        try:
            require_current_settlement(db, ticket, evidence)
        except HTTPException:
            return False
        return await recover_paid_delivery_start(db, ticket)
    attempts = [] if versioned else evidence.get("payment_attempts") or []
    references = [payment.get("reference")] + [
        row.get("order_no") for row in reversed(attempts) if isinstance(row, dict)
    ]
    for order_no in dict.fromkeys(str(ref or "").strip() for ref in references):
        if order_no:
            order = find_matching_paid_order(int(ticket.user_id), expected_out_trade_no=order_no)
            if isinstance(order, dict):
                break
    else:
        return False
    try:
        paid_amount = verified_delivery_amount(
            order, quote, ticket.user_id, order_no, versioned=versioned
        )
        check_delivery_binding(db, ticket, evidence)
    except (ValueError, HTTPException):
        return False
    now = datetime.now(UTC).isoformat()
    crm["payment"] = {
        **payment,
        "status": "paid",
        "amount_paid": paid_amount,
        "currency": str(crm["quote"].get("currency") or "CNY"),
        "reference": order_no,
        "provider_trade_no": str(order.get("trade_no") or ""),
        "verified_source": str(order.get("source") or "payment_ssot"),
        **(
            {
                "quote_revision": quote["revision"],
                "quote_terms_sha256": quote["terms_sha256"],
            }
            if versioned
            else {}
        ),
        "updated_at": now,
    }
    evidence["crm"] = crm
    return await persist_delivery_update(
        db,
        ticket,
        evidence,
        operation="payment",
        event_type="custom_delivery_payment_verified",
        detail={
            "order_no": order_no,
            "amount": paid_amount,
            "source": "authoritative_payment_order",
        },
    )


@router.post("/custom-deliveries/{ticket_id}/payment-checkout")
async def create_custom_delivery_checkout(
    ticket_id: int,
    body: CustomDeliveryPaymentCheckoutBody,
    db: Session = Depends(get_db),
    user: User = Depends(_get_current_user),
):
    ticket = _visible_ticket_or_404(db, user, ticket_id)
    if ticket.intent != "custom_delivery" or int(ticket.user_id) != int(user.id):
        raise HTTPException(404, "定制交付工单不存在")
    evidence = _custom_delivery_evidence(ticket)
    if custom_delivery_pricing_mode(evidence) != "post_delivery_addon":
        raise HTTPException(409, "首次内含交付不需要重新付款")
    crm = custom_delivery_crm(evidence)
    quote = crm["quote"]
    if str(quote.get("status") or "") != "accepted":
        raise HTTPException(409, "请先确认报价后再付款")
    try:
        amount = float(quote.get("amount") or 0)
    except (TypeError, ValueError):
        amount = 0
    if amount <= 0:
        raise HTTPException(409, "已确认报价金额无效")
    if str(crm["payment"].get("status") or "") == "paid":
        raise HTTPException(409, "本定制交付已完成付款")
    versioned = governed_quote_required(evidence, quote)
    check_delivery_binding(db, ticket, evidence)
    if versioned:
        if not confirmed_quote(ticket, evidence, quote):
            raise HTTPException(409, "报价版本尚未经客户确认或范围发生变化")
        prior = evidence.get("quote_checkout_claim")
        if isinstance(prior, dict):
            if (
                prior.get("terms_sha256") != quote.get("terms_sha256")
                or prior.get("revision") != quote.get("revision")
                or prior.get("pay_channel") != body.pay_channel
                or not prior.get("order_no")
            ):
                raise HTTPException(409, "原付款创建待核对，不可重复创建")
            # Transport replay is safe only once the exact order is persisted.
            return {
                "ok": True,
                "order_id": prior["order_no"],
                "type": prior.get("checkout_type", ""),
                "redirect_url": prior.get("redirect_url", ""),
                "qr_code": prior.get("qr_code", ""),
                "checkout_path": prior.get("checkout_path", ""),
                "total_amount": f"{amount:.2f}",
            }
        if not unexpired(quote, datetime.now(UTC)):
            raise HTTPException(409, "已确认报价已过期，请核对")
        # Reserve the original ticket before external I/O. If provider outcome is
        # uncertain, retain the claim; do not create a second payable order.
        evidence["quote_checkout_claim"] = {
            "terms_sha256": quote["terms_sha256"],
            "revision": quote["revision"],
            "pay_channel": body.pay_channel,
            "created_at": datetime.now(UTC).isoformat(),
        }
        if not _save_delivery_evidence(db, ticket, evidence):
            raise HTTPException(409, "工单已变化，请勿重复付款")
        db.commit()
        db.refresh(ticket)
    checkout_claim_revision = _ticket_revision(ticket) if versioned else None
    checkout = await create_custom_delivery_payment_order(
        int(user.id),
        ticket_no=str(ticket.ticket_no),
        subject=f"定制交付新增开发·{str(ticket.title or ticket.ticket_no)}",
        total_amount=f"{amount:.2f}",
        pay_channel=body.pay_channel,
    )
    if not checkout.get("ok") or not str(checkout.get("order_id") or "").strip():
        raise HTTPException(502, str(checkout.get("message") or "支付单创建失败"))
    order_no = str(checkout["order_id"])
    now = datetime.now(UTC).isoformat()
    crm["payment"] = {
        **crm["payment"],
        "status": "unpaid",
        "amount_paid": 0,
        "currency": str(quote.get("currency") or "CNY"),
        "reference": order_no,
        "checkout_type": str(checkout.get("type") or ""),
        "checkout_path": str(checkout.get("checkout_path") or ""),
        "created_at": now,
        "updated_at": now,
    }
    attempts = [row for row in evidence.get("payment_attempts", []) if isinstance(row, dict)]
    attempts.append(
        {
            "order_no": order_no,
            "amount": amount,
            "currency": str(quote.get("currency") or "CNY"),
            "pay_channel": body.pay_channel,
            "checkout_type": str(checkout.get("type") or ""),
            "checkout_path": str(checkout.get("checkout_path") or ""),
            "created_at": now,
        }
    )
    evidence["payment_attempts"] = attempts[-20:]
    evidence["crm"] = crm
    if versioned:
        evidence["quote_checkout_claim"].update(
            order_no=order_no,
            checkout_type=str(checkout.get("type") or ""),
            checkout_path=str(checkout.get("checkout_path") or ""),
            redirect_url=str(checkout.get("redirect_url") or ""),
            qr_code=str(checkout.get("qr_code") or ""),
        )
    # Payment reconciliation can commit the original production while checkout waits.
    if not _save_delivery_evidence(db, ticket, evidence, expected=checkout_claim_revision):
        raise HTTPException(409, "工单已变化，请刷新后核对原付款及交付状态")
    audit(
        db,
        event_type="custom_delivery_payment_order_created",
        session_id=int(ticket.session_id),
        ticket_id=int(ticket.id),
        actor=user,
        actor_type="user",
        detail={
            "order_no": order_no,
            "amount": amount,
            "pay_channel": body.pay_channel,
            "source": "customer_delivery_portal",
        },
    )
    db.commit()
    return {
        "ok": True,
        "order_id": order_no,
        "type": str(checkout.get("type") or ""),
        "redirect_url": str(checkout.get("redirect_url") or ""),
        "qr_code": str(checkout.get("qr_code") or ""),
        "checkout_path": str(checkout.get("checkout_path") or ""),
        "total_amount": f"{amount:.2f}",
    }
