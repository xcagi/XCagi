"""Bind a purchase approval request to the original ERP outbox and workbench row."""

from __future__ import annotations

import json
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import select

from app.application.workflow.approval_service import ApprovalPersistenceError
from app.db.models.approval import ApprovalRequest
from app.db.models.purchase import PurchaseInbound, PurchaseInboundEvent
from app.db.models.user import User
from app.domain.context.current_request import current_tenant_id, owned_tenant_scope
from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest


def _validate_source(db, event, tenant):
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
    if source is None or source.state not in {"dispatching", "queued", "unconfirmed"}:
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
        db.query(PurchaseInbound).filter_by(id=source.inbound_id, tenant_id=tenant).one_or_none()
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
    if (
        db.query(User.id)
        .filter_by(id=actor, tenant_id=tenant, is_active=True)
        .with_for_update()
        .first()
        is None
    ):
        raise ValueError("原申请人不再属于该企业或已停用")
    return actor


def _read_request(db, request_id, plan_id, node, tenant, actor):
    row = db.query(ApprovalRequest).filter_by(request_no=request_id).one_or_none()
    if row is None:
        return None
    data = json.loads(row.business_data or "{}")
    if (
        not isinstance(data, dict)
        or row.tenant_id != tenant
        or row.applicant_id != actor
        or row.business_type != "workflow_tool"
        or any(
            data.get(k) != v
            for k, v in {
                "plan_id": plan_id,
                "node_id": node.node_id,
                "tool_id": node.tool_id,
                "action": node.action,
                "params": node.params,
            }.items()
        )
    ):
        raise ValueError("已有审批与原采购申请不一致")
    return {
        "approval_id": row.request_no,
        "plan_id": plan_id,
        "status": row.status,
        "workspace_request_id": row.id,
        "business_id": node.params["business_id"],
    }


def persist_purchase_approval(event, node, service):
    from app.db.session import get_db

    # The envelope's claimed tenant never authorizes the initial lookup. Read only
    # the stored tenant ID, then bind every subsequent lookup to it.
    with get_db() as db:
        tenant = db.execute(
            select(PurchaseInboundEvent.__table__.c.tenant_id).where(
                PurchaseInboundEvent.__table__.c.event_id == event.metadata.event_id
            )
        ).scalar_one_or_none()
    if type(tenant) is not int or tenant <= 0 or current_tenant_id() not in (None, tenant):
        raise ValueError("审批事件缺少本企业的原始入库记录")
    with owned_tenant_scope(tenant):
        with get_db() as db:
            actor = _validate_source(db, event, tenant)
            key = uuid5(
                NAMESPACE_URL, f"xcagi:purchase-approval:{tenant}:{node.params['business_id']}"
            ).hex
            request_id, plan_id = key, f"finance-purchase-{key}"
            node.params["source_event_id"] = event.metadata.event_id
            node.params["tenant_id"] = tenant
            existing = _read_request(db, request_id, plan_id, node, tenant, actor)
            if existing:
                return {**existing, "replayed": True}
            # Old handlers allocated a random plan/request for the same receipt.
            # A historic match requires reconciliation before another submission.
            pattern = f"%finance-purchase_inbound-{node.params['business_id']}-%"
            table = ApprovalRequest.__table__
            if db.execute(
                select(table.c.id)
                .where(
                    table.c.business_type == "workflow_tool",
                    (table.c.tenant_id == tenant) | table.c.tenant_id.is_(None),
                    table.c.business_data.like(pattern),
                )
                .limit(1)
            ).first():
                raise ValueError("发现旧采购审批，需核对原申请")

        @contextmanager
        def validate_registration(db, _request, _context):
            _validate_source(db, event, tenant)
            yield None

        try:
            service.create_approval_request(
                plan_id,
                node,
                runtime_context={"local_user_id": str(actor), "tenant_id": str(tenant)},
                request_id=request_id,
                require_persistence=True,
                registration=validate_registration,
            )
            replayed = False
        except ApprovalPersistenceError:
            # A concurrent receiver can already have committed the same unique request.
            replayed = True
        with get_db() as db:
            receipt = _read_request(db, request_id, plan_id, node, tenant, actor)
            if receipt is None:
                raise ValueError("审批工作台未读到原采购申请")
            return {**receipt, "replayed": replayed}
