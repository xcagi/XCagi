"""Verify a purchase approval against its immutable source and active ERP owners."""

import json
from decimal import Decimal, InvalidOperation

from app.db.models.purchase import PurchaseInbound, PurchaseInboundEvent
from app.db.models.tenant import Tenant
from app.db.models.user import User
from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest


def validate_purchase_approval_source(
    db, event, tenant, *, allowed_states=frozenset({"dispatching", "queued", "unconfirmed"})
):
    """Return the original outbox and posted receipt under an active, verified owner."""
    source = (
        db.query(PurchaseInboundEvent)
        .filter_by(
            tenant_id=tenant,
            event_id=event.metadata.event_id,
            event_type="finance.approval_requested",
        )
        .with_for_update()
        .one_or_none()
    )
    if source is None or source.state not in allowed_states:
        raise ValueError("采购审批缺少可核实的投递记录")
    envelope = json.loads(source.envelope)
    if (
        not isinstance(envelope, dict)
        or not isinstance(envelope.get("metadata"), dict)
        or not isinstance(envelope.get("payload"), dict)
    ):
        raise ValueError("采购审批原始信封不完整")
    metadata = envelope["metadata"]
    data = envelope["payload"]
    keys = (
        "tenant_id",
        "business_type",
        "business_id",
        "amount",
        "applicant_id",
        "verified_applicant_id",
        "inbound_no",
        "supplier_id",
        "task_id",
        "invoice_no",
        "ocr_request_id",
    )
    actor = data.get("verified_applicant_id")
    if (
        envelope.get("event_type") != source.event_type
        or event.event_type != source.event_type
        or metadata.get("source") != "InventoryServiceDomain"
        or not metadata.get("causation_id")
        or not metadata.get("correlation_id")
        or any(
            metadata.get(k) != getattr(event.metadata, k)
            for k in ("event_id", "source", "causation_id", "correlation_id")
        )
        or canonical_digest([data.get(k) for k in keys])
        != canonical_digest([event.payload.get(k) for k in keys])
        or data.get("tenant_id") != tenant
        or data.get("business_type") != "purchase_inbound"
        or type(actor) is not int
        or actor <= 0
        or str(actor) != str(data.get("applicant_id"))
        or data.get("business_id") != source.inbound_id
    ):
        raise ValueError("采购审批的原事件或申请人身份未经核实")
    inbound = (
        db.query(PurchaseInbound)
        .filter_by(id=source.inbound_id, tenant_id=tenant)
        .with_for_update()
        .one_or_none()
    )
    try:
        original_amount = Decimal(str(data.get("amount")))
    except InvalidOperation as exc:
        raise ValueError("采购原件金额无法核实") from exc
    if (
        inbound is None
        or not original_amount.is_finite()
        or inbound.inbound_no != data.get("inbound_no")
        or inbound.supplier_id != data.get("supplier_id")
        or inbound.total_amount != original_amount
    ):
        raise ValueError("采购审批与入库原单不一致")
    if db.query(Tenant.id).filter_by(id=tenant, is_active=True).with_for_update().first() is None:
        raise ValueError("采购原申请的企业已停用或无法核实")
    if (
        db.query(User.id)
        .filter_by(id=actor, tenant_id=tenant, is_active=True)
        .with_for_update()
        .first()
        is None
    ):
        raise ValueError("原申请人不再属于该企业或已停用")
    return source, inbound
