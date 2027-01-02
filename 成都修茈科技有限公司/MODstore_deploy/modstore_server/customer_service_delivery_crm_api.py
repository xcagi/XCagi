"""定制交付商务 CRM API。"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from modstore_server.api.deps import get_current_user, get_db
from modstore_server.customer_delivery_quote_policy import (
    _money,
    current_quote_terms,
    governed_quote,
    governed_quote_required,
    payment_locked,
    unexpired,
    verified_delivery_amount,
)
from modstore_server.customer_delivery_workbench_start import persist_delivery_update
from modstore_server.customer_service_api_helpers import (
    visible_ticket_or_404 as _visible_ticket_or_404,
)
from modstore_server.customer_service_delivery_api import (
    _custom_delivery_evidence,
    _custom_delivery_payload,
)
from modstore_server.customer_service_delivery_models import (
    CustomDeliveryCrmUpdateBody,
    CustomDeliveryQuoteDecisionBody,
    CustomDeliveryQuoteProposalBody,
    custom_delivery_crm,
    custom_delivery_pricing_mode,
)
from modstore_server.customer_service_tools import audit, json_loads
from modstore_server.models import User
from modstore_server.models_cs import CustomerServiceAuditLog
from modstore_server.enterprise_solution_api import check_delivery_binding
from modstore_server.payment_cs_internal import find_matching_paid_order

router = APIRouter()


@router.post("/custom-deliveries/{ticket_id}/crm")
async def update_custom_delivery_crm(
    ticket_id: int,
    body: CustomDeliveryCrmUpdateBody,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if not user.is_admin:
        raise HTTPException(403, "需要管理员权限")
    ticket = _visible_ticket_or_404(db, user, ticket_id)
    if ticket.intent != "custom_delivery":
        raise HTTPException(404, "定制交付工单不存在")
    evidence = _custom_delivery_evidence(ticket)
    crm = custom_delivery_crm(evidence)
    now = datetime.now(UTC).isoformat()
    if body.section == "assignment":
        owner = body.owner_name.strip()
        if len(owner) < 2:
            raise HTTPException(422, "请填写交付负责人")
        crm["assignment"] = {
            "status": "assigned",
            "owner_name": owner,
            "assigned_at": now,
            "note": body.note.strip(),
        }
    elif body.section == "quote":
        if governed_quote_required(evidence, crm["quote"]):
            raise HTTPException(409, "版本报价必须使用原报价提案与客户确认流程")
        status = body.status.strip() or "draft"
        if status not in {"draft", "sent", "accepted", "rejected", "waived"}:
            raise HTTPException(422, "报价状态无效")
        if status != "waived" and (body.amount is None or body.amount <= 0):
            raise HTTPException(422, "报价金额必须大于 0")
        if status in {"sent", "accepted"} and not body.number.strip():
            raise HTTPException(422, "报价单号不能为空")
        crm["quote"] = {
            "status": status,
            "quote_no": body.number.strip(),
            "amount": body.amount or 0,
            "currency": body.currency.strip().upper() or "CNY",
            "valid_until": body.valid_until.strip(),
            "note": body.note.strip(),
            "updated_at": now,
        }
    elif body.section == "contract":
        status = body.status.strip() or "draft"
        if status not in {"draft", "sent", "signed", "void", "waived"}:
            raise HTTPException(422, "合同状态无效")
        if status in {"sent", "signed"} and not body.number.strip():
            raise HTTPException(422, "合同编号不能为空")
        if status == "signed" and not body.reference.strip():
            raise HTTPException(422, "已签合同必须填写文件或签署凭证")
        crm["contract"] = {
            "status": status,
            "contract_no": body.number.strip(),
            "reference": body.reference.strip(),
            "note": body.note.strip(),
            "updated_at": now,
        }
    else:
        if governed_quote_required(evidence, crm["quote"]):
            raise HTTPException(409, "版本报价必须由实际支付订单核对，不能手工修改收款")
        status = body.status.strip() or "unpaid"
        if status not in {"unpaid", "partial", "paid", "refunded", "waived"}:
            raise HTTPException(422, "收款状态无效")
        if status in {"partial", "paid"} and (body.amount is None or body.amount <= 0):
            raise HTTPException(422, "到账金额必须大于 0")
        if status in {"partial", "paid"} and not body.reference.strip():
            raise HTTPException(422, "收款状态不能只靠手工点选，请填写支付流水或线下凭证")
        quote = crm["quote"]
        quote_amount = float(quote.get("amount") or 0)
        if status == "paid" and quote_amount > 0 and float(body.amount or 0) < quote_amount:
            raise HTTPException(409, "到账金额小于已确认报价，应记为部分收款")
        addon = custom_delivery_pricing_mode(evidence) == "post_delivery_addon"
        reference = body.reference.strip()
        if addon and reference != (crm["payment"].get("reference") or ""):
            # A manual intermediate state must not rebind the next reconciliation.
            raise HTTPException(409, "收款单号与本工单不一致")
        if addon and status == "paid":
            order = find_matching_paid_order(int(ticket.user_id), expected_out_trade_no=reference)
            try:
                actual = verified_delivery_amount(order, quote, ticket.user_id, reference)
                currency = body.currency.strip().upper() or "CNY"
                if actual != body.amount or currency != (quote.get("currency") or "CNY"):
                    raise ValueError
            except ValueError as exc:
                raise HTTPException(409, "实收金额或币种与报价、登记不一致") from exc
        crm["payment"] = {
            "status": status,
            "amount_paid": body.amount or 0,
            "currency": body.currency.strip().upper() or "CNY",
            "reference": body.reference.strip(),
            "note": body.note.strip(),
            "updated_at": now,
        }
    evidence["crm"] = crm
    evidence["schema_version"] = max(int(evidence.get("schema_version") or 1), 3)
    payload = await _custom_delivery_payload(ticket)
    artifacts = payload.get("custom_delivery", {}).get("artifacts", [])
    if artifacts:
        evidence["delivery_artifacts"] = artifacts
    changed = await persist_delivery_update(
        db,
        ticket,
        evidence,
        operation="crm",
        event_type=f"custom_delivery_crm_{body.section}_updated",
        actor=user,
        actor_type="admin",
        detail={
            "section": body.section,
            "status": crm[body.section].get("status"),
            "source": "admin_delivery_center",
        },
    )
    if not changed:
        raise HTTPException(409, "工单已变化或原生产结果尚待回读，请刷新后重试")
    db.commit()
    db.refresh(ticket)
    return await _custom_delivery_payload(ticket)


@router.post("/custom-deliveries/{ticket_id}/quote-proposal")
async def propose_custom_delivery_quote(
    ticket_id: int,
    body: CustomDeliveryQuoteProposalBody,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Existing authorized seller identity can price within fixed company bounds."""
    if not user.is_admin:
        raise HTTPException(403, "需要管理员权限")
    ticket = _visible_ticket_or_404(db, user, ticket_id)
    evidence = _custom_delivery_evidence(ticket)
    if (
        ticket.intent != "custom_delivery"
        or custom_delivery_pricing_mode(evidence) != "post_delivery_addon"
    ):
        raise HTTPException(409, "本工单不适用独立定制报价")
    crm = custom_delivery_crm(evidence)
    quote = crm["quote"]
    check_delivery_binding(db, ticket, evidence)
    if payment_locked(evidence, crm) or quote.get("status") == "accepted":
        raise HTTPException(409, "已确认或已发起付款的报价不可修改")
    revision = quote.get("revision", 0)
    if body.expected_revision != revision:
        raise HTTPException(409, "报价已变化，请重新查看最新版本")
    try:
        new_quote = governed_quote(
            db,
            ticket,
            evidence,
            actor_market_user_id=int(user.id),
            revision=revision + 1,
            days=body.days,
            input_k=body.input_k,
            output_k=body.output_k,
            requested_amount=body.requested_amount,
            now=datetime.now(UTC),
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    # Store the superseded public terms, bounded as other workbench evidence.
    history = evidence.get("quote_history", [])
    history = [row for row in history if isinstance(row, dict)]
    if revision:
        history.append(quote)
    evidence["quote_history"] = history[-20:]
    crm["quote"] = new_quote
    evidence["crm"] = crm
    if not await persist_delivery_update(
        db,
        ticket,
        evidence,
        operation="crm",
        event_type="custom_delivery_quote_proposed",
        actor=user,
        actor_type="admin",
        detail={
            "revision": new_quote["revision"],
            "terms_sha256": new_quote["terms_sha256"],
        },
    ):
        raise HTTPException(409, "工单已变化，请重新核对")
    return await _custom_delivery_payload(ticket)


@router.post("/custom-deliveries/{ticket_id}/quote-decision")
async def decide_custom_delivery_quote(
    ticket_id: int,
    body: CustomDeliveryQuoteDecisionBody,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Only the original customer can accept or counter an exact current offer."""
    ticket = _visible_ticket_or_404(db, user, ticket_id)
    if ticket.intent != "custom_delivery" or int(ticket.user_id) != int(user.id):
        raise HTTPException(404, "定制交付工单不存在")
    evidence = _custom_delivery_evidence(ticket)
    crm = custom_delivery_crm(evidence)
    quote = crm["quote"]
    if body.action != "reject":
        check_delivery_binding(db, ticket, evidence)
    now = datetime.now(UTC)
    if (
        payment_locked(evidence, crm)
        or quote.get("status") != "sent"
        or not current_quote_terms(ticket, evidence, quote)
        or not unexpired(quote, now)
        or quote.get("revision") != body.revision
        or quote.get("terms_sha256") != body.terms_sha256
    ):
        raise HTTPException(409, "报价已变化、过期或不可确认")
    if body.action == "counter":
        try:
            amount = _money(body.counter_amount)
            if amount <= 0 or amount != amount.quantize(_money("0.01")):
                raise ValueError("invalid")
        except ValueError as exc:
            raise HTTPException(422, "请填写有效的还价金额") from exc
        quote["counter_amount"] = float(amount)
    elif body.counter_amount is not None:
        raise HTTPException(422, "还价金额只能用于还价")
    quote["status"] = "accepted" if body.action == "accept" else "rejected"
    quote["customer_decision"] = body.action
    quote["customer_decided_at"] = now.isoformat()
    if body.action == "accept":
        quote["accepted_by"] = int(user.id)
        quote["accepted_terms_sha256"] = body.terms_sha256
    if body.action == "counter" and body.revision == 1:
        receipt = (
            db.query(CustomerServiceAuditLog)
            .filter_by(
                ticket_id=ticket.id, actor_type="system", event_type="custom_delivery_auto_quote"
            )
            .first()
        )
        detail = json_loads(receipt.detail_json, {}) if receipt else {}
        if detail.get("terms_sha256") == body.terms_sha256:
            if amount >= _money(quote["amount"]):
                raise HTTPException(422, "还价需低于当前报价，可直接确认原价")
            try:
                revised = governed_quote(
                    db,
                    ticket,
                    evidence,
                    actor_market_user_id=None,
                    revision=2,
                    requested_amount=body.counter_amount,
                    original=quote,
                    now=now,
                    **detail["effort"],
                )
            except ValueError as exc:
                outcome = {"blocked": str(exc)}
            else:
                evidence["quote_history"] = [quote]
                quote = revised
                outcome = {"terms_sha256": revised["terms_sha256"]}
            audit(
                db,
                ticket_id=ticket.id,
                session_id=ticket.session_id,
                actor_type="system",
                event_type="custom_delivery_auto_counter",
                detail=outcome,
            )
    crm["quote"] = quote
    evidence["crm"] = crm
    if not await persist_delivery_update(
        db,
        ticket,
        evidence,
        operation="crm",
        event_type="custom_delivery_quote_customer_decision",
        actor=user,
        actor_type="user",
        detail={"revision": body.revision, "action": body.action},
    ):
        raise HTTPException(409, "工单已变化，请重新核对")
    return await _custom_delivery_payload(ticket)
