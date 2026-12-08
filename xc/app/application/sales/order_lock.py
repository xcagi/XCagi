"""Shared sales order lock for accounting operations; no new transaction owner."""

from __future__ import annotations

from typing import Any

from app.db.models import SalesOrder
from app.infrastructure.tenant_scope import apply_tenant_filter


def lock_sales_order(db: Any, sales_order_id: int, *, tenant_id: int | None = None) -> Any:
    """Serialize order-scoped accounting writes on SQLite AND PostgreSQL.

    SELECT FOR UPDATE is ignored by SQLite. A tenant-filtered no-op UPDATE
    acquires its write lock before reading balances, and a row lock on PG.
    The caller retains the lock until its transaction ends.
    """
    db.flush()  # Preserve caller-owned changes before populate_existing refreshes.
    query = apply_tenant_filter(db.query(SalesOrder), SalesOrder, tenant_id=tenant_id).filter(
        SalesOrder.id == int(sales_order_id)
    )
    if tenant_id is not None:
        query = query.filter(SalesOrder.tenant_id == tenant_id)
    if (
        # Preserve the source revision when the only purpose of the write is locking.
        query.update(
            {
                SalesOrder.paid_amount: SalesOrder.paid_amount,
                SalesOrder.updated_at: SalesOrder.updated_at,
            },
            synchronize_session=False,
        )
        != 1
    ):
        return None
    return query.populate_existing().first()
