"""Read-only industry batch evidence projected from existing ERP stock facts."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from app.db.models.inventory import InventoryLedger, InventoryTransaction
from app.db.models.mrp import ManufacturingOrder
from app.db.session import get_db
from app.domain.app_pure.manufacturing_industry_rules import plan_expiry_candidates
from app.infrastructure.tenant_scope import owned_tenant_scope

_LIMIT = 1000


def _owned_tenant(tenant_id: int) -> int:
    if type(tenant_id) is not int or tenant_id <= 0:
        raise PermissionError("owned tenant required")
    return tenant_id


def _positive_id(value: int) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError("positive identifier required")
    return value


def _bounded(db, statement) -> list[Any]:
    rows = list(db.scalars(statement.limit(_LIMIT + 1)).all())
    if len(rows) > _LIMIT:
        raise ValueError("batch evidence exceeds bounded query; narrow source selection")
    return rows


def _stock(row: InventoryLedger) -> dict[str, Any]:
    return {
        "id": row.id,
        "product_id": row.product_id,
        "warehouse_id": row.warehouse_id,
        "location_id": row.location_id,
        "batch_no": row.batch_no,
        "quantity": str(row.quantity) if row.quantity is not None else None,
        "available_quantity": str(row.available_quantity) if row.available_quantity is not None else None,
        "unit": row.unit,
        "in_date": row.in_date.isoformat() if row.in_date else None,
        "expire_date": row.expire_date.isoformat() if row.expire_date else None,
    }


def _movement(row: InventoryTransaction) -> dict[str, Any]:
    return {
        "transaction_id": row.id,
        "ledger_id": row.ledger_id,
        "transaction_type": row.transaction_type,
        "product_id": row.product_id,
        "warehouse_id": row.warehouse_id,
        "location_id": row.location_id,
        "batch_no": row.batch_no,
        "quantity": str(row.quantity),
        "reference_type": row.reference_type,
        "reference_id": row.reference_id,
        "sales_order_id": row.sales_order_id,
        "sales_order_item_id": row.sales_order_item_id,
        "transaction_date": row.transaction_date.isoformat() if row.transaction_date else None,
    }


def read_batch_evidence(
    *, tenant_id: int, product_id: int, batch_no: str
) -> dict[str, Any]:
    """Read exact lot movements and shared manufacturing-order references.

    Related movements are evidence of a shared order, not proof that a
    particular input lot became a particular output lot. Missing evidence is
    not filled by inference, and stock/production state is never changed.
    """
    tenant = _owned_tenant(tenant_id)
    pid = _positive_id(product_id)
    if not isinstance(batch_no, str) or not batch_no.strip() or len(batch_no) > 50:
        raise ValueError("batch identifier required")
    batch = batch_no.strip()
    ledger = InventoryLedger
    txn = InventoryTransaction
    order = ManufacturingOrder
    with owned_tenant_scope(tenant), get_db() as db:
        stock = _bounded(
            db, select(ledger).where(
                ledger.tenant_id == tenant, ledger.product_id == pid, ledger.batch_no == batch,
            ).order_by(ledger.id)
        )
        movements = _bounded(
            db, select(txn).where(
                txn.tenant_id == tenant, txn.product_id == pid, txn.batch_no == batch,
            ).order_by(txn.id)
        )
        order_ids = sorted({
            row.reference_id for row in movements
            if row.reference_type == "manufacturing" and row.reference_id is not None
        })
        orders = []
        related = []
        if order_ids:
            orders = _bounded(
                db, select(order).where(
                    order.tenant_id == tenant, order.id.in_(order_ids),
                ).order_by(order.id)
            )
            verified_order_ids = [row.id for row in orders]
            if verified_order_ids:
                related = _bounded(
                    db, select(txn).where(
                        txn.tenant_id == tenant,
                        txn.reference_type == "manufacturing",
                        txn.reference_id.in_(verified_order_ids),
                    ).order_by(txn.id)
                )
        found_order_ids = {row.id for row in orders}
        return {
            "product_id": pid,
            "batch_no": batch,
            "source_found": bool(stock or movements),
            "inventory": [_stock(row) for row in stock],
            "movements": [_movement(row) for row in movements],
            "related_manufacturing_orders": [
                {"id": row.id, "order_no": row.order_no, "product_id": row.product_id,
                 "status": row.status}
                for row in orders
            ],
            "related_order_movements": [_movement(row) for row in related],
            "unresolved_manufacturing_order_ids": sorted(set(order_ids) - found_order_ids),
            "related_movements_without_batch": [row.id for row in related if not row.batch_no],
            "complete_traceability_verified": False,
            "quality_release_verified": False,
        }


def read_expiry_candidates(
    *, tenant_id: int, product_id: int, warehouse_id: int, quantity: Any,
    unit: str, as_of: str,
) -> dict[str, Any]:
    """Use the tenant's real inventory ledger, not client-supplied stock rows."""
    tenant = _owned_tenant(tenant_id)
    pid = _positive_id(product_id)
    wid = _positive_id(warehouse_id)
    ledger = InventoryLedger
    with owned_tenant_scope(tenant), get_db() as db:
        lots = _bounded(
            db, select(ledger).where(
                ledger.tenant_id == tenant, ledger.product_id == pid,
                ledger.warehouse_id == wid,
            ).order_by(ledger.id)
        )
        return plan_expiry_candidates(
            product_id=pid, warehouse_id=wid, quantity=quantity, unit=unit,
            as_of=as_of, lots=[_stock(row) for row in lots],
        )
