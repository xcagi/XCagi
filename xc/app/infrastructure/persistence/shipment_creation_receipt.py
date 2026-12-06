"""Bind only formally issued shipment commands to their host tenant before publication."""

from __future__ import annotations

import json
import uuid

from sqlalchemy import select

from app.db.models.shipment import ShipmentCreationReceipt
from app.db.models.tenant import Tenant
from app.domain.context.current_request import current_tenant_id
from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest

SHIPMENT_EVENT_ID = "_shipment_creation_event_id"


def shipment_inputs(payload):
    # The command reply token belongs to the current transport waiter.
    return {
        k: v
        for k, v in payload.items()
        if k
        not in {
            "_command_reply_id",
            SHIPMENT_EVENT_ID,
            "_neuro_remote_ingest",
            "_neuro_origin_instance",
        }
    }


def admit_shipment_creation(event_id, payload):
    from app.db.session import get_db

    tenant = current_tenant_id()
    if type(tenant) is not int or tenant <= 0:
        raise ValueError("发货单缺少可核实的签发企业")
    if "tenant_id" in payload and str(payload["tenant_id"]) != str(tenant):
        raise ValueError("发货单企业与当前授权不一致")
    with get_db() as db:
        if (
            db.execute(
                select(Tenant.id).where(Tenant.id == tenant, Tenant.is_active.is_(True))
            ).scalar_one_or_none()
            is None
        ):
            raise ValueError("发货单企业已停用或无法核实")
        inputs = shipment_inputs(payload)
        db.add(
            ShipmentCreationReceipt(
                event_id=event_id,
                tenant_id=tenant,
                input_digest=canonical_digest(inputs),
                inputs=json.dumps(inputs, ensure_ascii=False, allow_nan=False),
            )
        )


def prepare_shipment_payload(payload):
    event_id = str(uuid.uuid4())
    admit_shipment_creation(event_id, payload)
    return {**payload, SHIPMENT_EVENT_ID: event_id}


def issued_shipment_event(event_id, payload):
    """Confirm the producer-owned locator before assigning it to a transport envelope."""
    from app.db.session import get_db

    tenant = current_tenant_id()
    if type(tenant) is not int or tenant <= 0 or not isinstance(event_id, str):
        return False
    with get_db() as db:
        return (
            db.execute(
                select(ShipmentCreationReceipt.event_id).where(
                    ShipmentCreationReceipt.event_id == event_id,
                    ShipmentCreationReceipt.tenant_id == tenant,
                    ShipmentCreationReceipt.input_digest
                    == canonical_digest(shipment_inputs(payload)),
                )
            ).scalar_one_or_none()
            is not None
        )


def read_shipment_creation_receipt(event_id):
    """Read the original issuance or business result only in its current tenant."""
    from app.db.models.shipment import ShipmentRecord
    from app.db.session import get_db

    tenant = current_tenant_id()
    if type(tenant) is not int or tenant <= 0:
        return None
    with get_db() as db:
        receipt = (
            db.query(ShipmentCreationReceipt)
            .filter_by(tenant_id=tenant, event_id=event_id)
            .one_or_none()
        )
        if receipt is None:
            return None
        status = "issued"
        if receipt.shipment_id is not None:
            present = (
                db.query(ShipmentRecord.id)
                .filter_by(id=receipt.shipment_id, tenant_id=tenant, creation_event_id=event_id)
                .first()
            )
            status = "recorded" if present else "reconciliation_required"
        return {
            "event_id": event_id,
            "tenant_id": tenant,
            "input_digest": receipt.input_digest,
            "shipment_id": receipt.shipment_id,
            "status": status,
        }
