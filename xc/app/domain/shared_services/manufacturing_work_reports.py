"""Shop-floor reporting against the enterprise's authoritative production orders."""

from sqlalchemy import func

from app.db.models.mrp import ManufacturingOrder, ManufacturingWorkReport
from app.db.session import get_db
from app.domain.context.current_request import current_tenant_id
from app.domain.task_lifecycle.write_authority import write_transaction_guard


def _records(db, order):
    return db.query(ManufacturingWorkReport).filter_by(tenant_id=order.tenant_id, order_id=order.id)


def completion_report_error(db, order) -> str | None:
    """Called while holding the order transition lock in the inventory transaction."""
    report = ManufacturingWorkReport
    row = (
        _records(db, order)
        .with_entities(report.operation, func.sum(report.good_quantity))
        .group_by(report.operation)
        .having(func.sum(report.good_quantity) != order.quantity)
        .order_by(report.operation)
        .first()
    )
    if row:
        return f"工序 {row[0]} 已报合格 {row[1]}，计划 {order.quantity}，请核对后完工"
    return None


def record_work_report(
    order_id: int,
    *,
    request_id: str,
    operation: str,
    work_center: str,
    shift: str,
    good_quantity: int,
    operator: str,
) -> dict:
    tenant = current_tenant_id()
    if tenant is None:
        return {"success": False, "message": "缺少企业租户上下文"}
    fields = (request_id, operation, work_center, shift, operator)
    if any(
        not isinstance(v, str) or not v.strip() or len(v.strip()) > limit
        for v, limit in zip(fields, (80, 80, 80, 80, 200))
    ):
        return {"success": False, "message": "报工凭证、工序、工作中心、班次和经办人须有效"}
    if type(good_quantity) is not int or not 1 <= good_quantity <= 2147483647:
        return {"success": False, "message": "合格数量必须为正整数"}
    request_id, operation, work_center, shift, operator = [v.strip() for v in fields]
    with get_db() as db, write_transaction_guard.get()(db):
        orders = db.query(ManufacturingOrder).filter_by(tenant_id=tenant, id=order_id)
        # Take the same row lock as finish. SQLite ignores SELECT FOR UPDATE.
        # Assign existing values explicitly to avoid advancing the order timestamp on retries.
        locked = orders.update(
            {
                ManufacturingOrder.status: ManufacturingOrder.status,
                ManufacturingOrder.updated_at: ManufacturingOrder.updated_at,
            },
            synchronize_session=False,
        )
        if not locked:
            return {"success": False, "message": "工单不存在"}
        order = orders.one()
        records = _records(db, order)
        existing = records.filter_by(request_id=request_id).one_or_none()
        values = {
            "operation": operation,
            "work_center": work_center,
            "shift": shift,
            "good_quantity": good_quantity,
            "operator": operator,
        }
        if existing:
            if all(getattr(existing, key) == value for key, value in values.items()):
                return {"success": True, "data": existing.to_dict(), "already_posted": True}
            return {"success": False, "message": "报工凭证已使用，请核对原始记录"}
        if order.status != "in_progress":
            return {"success": False, "message": "仅生产中的工单可以报工"}
        completed = (
            records.filter_by(operation=operation)
            .with_entities(func.sum(ManufacturingWorkReport.good_quantity))
            .scalar()
            or 0
        )
        if completed + good_quantity > order.quantity:
            return {
                "success": False,
                "message": f"工序累计合格数量超过计划，剩余可报 {order.quantity - completed}",
            }
        row = ManufacturingWorkReport(
            tenant_id=tenant, order_id=order_id, request_id=request_id, **values
        )
        db.add(row)
        db.flush()
        return {"success": True, "data": row.to_dict(), "already_posted": False}


def list_work_reports(order_id: int, *, page: int = 1, per_page: int = 30) -> dict:
    tenant = current_tenant_id()
    if tenant is None:
        return {"success": False, "message": "缺少企业租户上下文"}
    if (
        type(page) is not int
        or type(per_page) is not int
        or not 1 <= page <= 2147483647
        or not 1 <= per_page <= 100
    ):
        return {"success": False, "message": "报工分页参数无效"}
    with get_db() as db:
        order = db.query(ManufacturingOrder).filter_by(tenant_id=tenant, id=order_id).one_or_none()
        if order is None:
            return {"success": False, "message": "工单不存在"}
        records = _records(db, order)
        page_rows = (
            records.order_by(ManufacturingWorkReport.id.desc())
            .offset((page - 1) * per_page)
            .limit(per_page)
        )
        return {
            "success": True,
            "data": [r.to_dict() for r in page_rows],
            "total": records.count(),
            "page": page,
            "per_page": per_page,
        }
