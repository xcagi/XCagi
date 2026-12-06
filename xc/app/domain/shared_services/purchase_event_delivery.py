"""Purchase receipt notifications committed with the original ERP write."""

from __future__ import annotations

import json
import math
import time

from sqlalchemy import update

from app.db.models.purchase import PurchaseInboundEvent
from app.domain.context.current_request import current_tenant_id, owned_tenant_scope
from app.neuro_bus.event_publisher_mixin import build_domain_event
from app.neuro_bus.events.events_base import EventPriority, NeuroEvent
from app.utils.json_safe import json_safe
from app.utils.operational_errors import RECOVERABLE_ERRORS


def verified_purchase_applicant(parent):
    """Bind the claimed applicant to the authenticated host context, before the ERP write."""
    from app.domain.aiopen.principal import ScreenPrincipal
    from app.domain.context.current_request import get_current_request
    from app.infrastructure.aiopen.principal_context import current_screen_principal
    from app.infrastructure.auth.dependencies import resolve_session_user

    if parent is None or parent.event_type != "inventory.auto_inbound_requested":
        return None
    tenant = current_tenant_id()
    applicant = parent.payload.get("applicant_id")
    if tenant is None or isinstance(applicant, bool) or not isinstance(applicant, (str, int)):
        return None
    principal = current_screen_principal()
    if principal is None and (request := get_current_request()) is not None:
        try:
            principal = ScreenPrincipal.from_user(resolve_session_user(request))
        except RECOVERABLE_ERRORS:
            return None
    if (
        principal is None
        or principal.tenant_id != str(tenant)
        or principal.principal_id != str(applicant)
    ):
        return None
    if not str(applicant).isascii() or not str(applicant).isdecimal() or len(str(applicant)) > 19:
        return None
    user_id = int(applicant)
    return user_id if 0 < user_id < 2**63 else None


def stage_purchase_events(db, inbound, payload, parent, verified_applicant_id):
    tenant = current_tenant_id()
    created = build_domain_event(
        "inventory.inbound_created",
        {**payload, "tenant_id": tenant},
        source="PurchaseService",
        priority=EventPriority.NORMAL,
        parent=parent,
    )
    events = [created]
    if parent is not None and parent.event_type == "inventory.auto_inbound_requested":
        approval = build_domain_event(
            "finance.approval_requested",
            {
                "tenant_id": tenant,
                "business_type": "purchase_inbound",
                "business_id": inbound.id,
                "amount": payload["total_amount"],
                "applicant_id": parent.payload.get("applicant_id"),
                "verified_applicant_id": verified_applicant_id,
                "inbound_no": inbound.inbound_no,
                "supplier_id": inbound.supplier_id,
                "invoice_no": parent.payload.get("invoice_no"),
                "ocr_request_id": parent.payload.get("ocr_request_id"),
            },
            source="InventoryServiceDomain",
            priority=EventPriority.HIGH,
            parent=parent,
        )
        events.append(approval)
    for event in events:
        db.add(
            PurchaseInboundEvent(
                event_id=event.metadata.event_id,
                inbound_id=inbound.id,
                tenant_id=tenant,
                event_type=event.event_type,
                envelope=json.dumps(
                    json_safe(event.to_dict()), ensure_ascii=False, allow_nan=False
                ),
                state="pending" if tenant is not None else "unscoped_review",
            )
        )
    return [event.metadata.event_id for event in events]


def submit_purchase_event(event_id, tenant_id, *, bus, sessions):
    """Claim before publishing. Only a definitely unattempted record can be submitted."""
    if tenant_id is None:
        return {"status": "unscoped_review", "event_id": event_id}
    if not bus.is_running:
        return {"status": "pending", "event_id": event_id}
    with owned_tenant_scope(tenant_id):
        with sessions() as db:
            row = (
                db.query(PurchaseInboundEvent)
                .filter_by(event_id=event_id, tenant_id=tenant_id)
                .first()
            )
            if row is None:
                raise RuntimeError("入库事件原件不可读")
            if row.state != "pending":
                return {"status": row.state, "event_id": event_id}
            try:
                event = NeuroEvent.from_dict(json.loads(row.envelope), preserve_queue_identity=True)
                if (
                    event.metadata.event_id != event_id
                    or event.event_type != row.event_type
                    or event.payload.get("tenant_id") != tenant_id
                    or not math.isfinite(event.metadata.timestamp)
                    or not math.isfinite(event.metadata.timeout_ms)
                ):
                    raise ValueError("入库事件与原单据身份不一致")
            except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
                db.execute(
                    update(PurchaseInboundEvent)
                    .where(
                        PurchaseInboundEvent.event_id == event_id,
                        PurchaseInboundEvent.tenant_id == tenant_id,
                        PurchaseInboundEvent.state == "pending",
                    )
                    .values(state="invalid")
                )
                db.commit()
                return {"status": "invalid", "event_id": event_id}
            if event.event_type == "inventory.inbound_created":
                # A posted fact remains valid after restart. Its original timestamp
                # is preserved; the worker gets the original execution budget again.
                elapsed = max(0.0, time.time() - event.metadata.timestamp)
                event.metadata.timeout_ms += math.ceil(elapsed * 1000)
            elif event.is_expired():
                return {"status": "pending", "event_id": event_id}
            claimed = db.execute(
                update(PurchaseInboundEvent)
                .where(
                    PurchaseInboundEvent.event_id == event_id,
                    PurchaseInboundEvent.tenant_id == tenant_id,
                    PurchaseInboundEvent.state == "pending",
                )
                .values(state="dispatching")
            ).rowcount
            db.commit()
            if claimed != 1:
                return {"status": "unconfirmed", "event_id": event_id}

        # An error after the transport call can mean acceptance. Retain this
        # state for reconciliation; neither restart nor another worker resends it.
        try:
            accepted = bus.publish(event, _preserve_queue_identity=True)
        except RECOVERABLE_ERRORS:
            accepted = False
        state = "queued" if accepted else "unconfirmed"
        with sessions() as db:
            db.execute(
                update(PurchaseInboundEvent)
                .where(
                    PurchaseInboundEvent.event_id == event_id,
                    PurchaseInboundEvent.tenant_id == tenant_id,
                    PurchaseInboundEvent.state == "dispatching",
                )
                .values(state=state)
            )
            db.commit()
        return {"status": state, "event_id": event_id}


def purchase_event_receipts(db, inbound_id, tenant_id):
    rows = db.query(PurchaseInboundEvent).filter_by(inbound_id=inbound_id, tenant_id=tenant_id)
    return [
        {
            "event_id": row.event_id,
            "event_type": row.event_type,
            "status": row.state,
            "automatic_recovery": row.state == "pending"
            and row.event_type == "inventory.inbound_created",
        }
        for row in rows.order_by(PurchaseInboundEvent.event_type)
    ]
