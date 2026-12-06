"""Drain definitely unsent purchase notifications on the existing dispatcher."""

import logging

from sqlalchemy import select

from app.db.models.purchase import PurchaseInboundEvent
from app.domain.context.current_request import current_tenant_id
from app.domain.shared_services.purchase_event_delivery import (
    PURCHASE_EVENT_TYPES,
    submit_purchase_event,
)
from app.utils.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)


def reconcile_purchase_notifications(*, repository, stopped, cursor):
    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
    from app.db.session import get_db
    from app.neuro_bus.bus import get_neuro_bus

    if stopped() or not isinstance(repository, SQLAlchemyAgentRunRepository):
        return 0
    bus = get_neuro_bus()
    if not bus.is_running:
        return 0
    # Only host discovery reads unscoped row identities. Publication reloads
    # the original envelope under the recorded tenant, then revalidates approvals.
    table = PurchaseInboundEvent.__table__
    query = select(table.c.tenant_id, table.c.event_id).where(
        table.c.event_type.in_(PURCHASE_EVENT_TYPES), table.c.state == "pending"
    )
    if (tenant := current_tenant_id()) is not None:
        query = query.where(table.c.tenant_id == tenant)
    with get_db() as db:
        pending = db.execute(
            query.where(table.c.event_id > cursor.get("after", ""))
            .order_by(table.c.event_id)
            .limit(20)
        ).all()
    if not pending:
        cursor.clear()
        return 0
    count = 0
    for tenant, event_id in pending:
        if stopped():
            break
        cursor["after"] = event_id
        try:
            receipt = submit_purchase_event(event_id, tenant, bus=bus, sessions=get_db)
        except RECOVERABLE_ERRORS:
            logger.exception("采购通知恢复失败 event_id=%s", event_id)
            continue
        count += receipt["status"] == "queued"
    return count
