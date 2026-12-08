"""Read committed ERP inventory and submit WMS counts through the existing inventory executor."""

from decimal import Decimal

from fastapi import HTTPException, Request
from sqlalchemy import and_, or_

from app.db.models.inventory import (
    InventoryLedger,
    InventoryTransaction,
    StorageLocation,
    Warehouse,
)
from app.db.models.product import Product
from app.db.session import get_db
from app.db.tenant_filter import tenant_filter_installed
from app.domain.shared_services.inventory_service import InventoryService
from app.infrastructure.tenant_scope import owned_tenant_scope
from app.mod_sdk.owner_workspace import workspace_actor_permissions
from app.mod_sdk.runtime_frontend import authorized_install

WMS_WORKSPACE_API_VERSION = 1
MOD_ID = "xcagi-wms"


def access(request: Request, *, edit=False, count=False):
    _, manifest, _ = authorized_install(request, MOD_ID)
    user, permissions = workspace_actor_permissions(request)
    tenant = getattr(user, "tenant_id", None)
    if type(tenant) is not int or tenant < 1 or type(user.id) is not int or user.id < 1:
        raise HTTPException(403, "仓储作业需要已绑定企业的具名账号")
    if getattr(request.state, "tutorial_active", False) is True:
        tenant = getattr(request.state, "tutorial_tenant_id", None)
        if (
            type(tenant) is not int
            or tenant <= 0
            or tenant != getattr(request.state, "tenant_id", None)
        ):
            raise HTTPException(403, "无法确认仓储演练的数据范围")
    if not tenant_filter_installed():
        raise HTTPException(503, "企业库存数据隔离尚未就绪")
    if MOD_ID not in manifest.get("required_entitlement_mod_ids", ()):
        raise HTTPException(403, "仓储扩展缺少其必需的权益声明")
    can_edit = "shipment.edit" in permissions and (
        not count or "tool.inventory.inventory_count" in permissions
    )
    if "shipment.view" not in permissions or (edit and not can_edit):
        raise HTTPException(403, "当前账号缺少仓储作业权限")
    return tenant, (user.id, str(user.username or user.id)), can_edit


def _inventory_rows(db, tenant, *, movements):
    """Require matching tenant, product, warehouse and bin for every returned identity."""
    ledger, tx, location = InventoryLedger, InventoryTransaction, StorageLocation
    base = tx if movements else ledger
    columns = [
        base.id,
        base.product_id,
        Product.name.label("product_name"),
        base.warehouse_id,
        Warehouse.name.label("warehouse_name"),
        base.location_id,
        location.code.label("location_code"),
        location.name.label("location_name"),
        base.batch_no,
        base.quantity,
        ledger.unit,
    ]
    if movements:
        columns.extend([tx.transaction_type, tx.reference_type, tx.reference_id])
    else:
        columns.extend([ledger.available_quantity, ledger.reserved_quantity])
    query = db.query(*columns).select_from(base)
    if movements:
        query = query.join(
            ledger,
            and_(
                ledger.id == tx.ledger_id,
                ledger.tenant_id == tenant,
                ledger.product_id == tx.product_id,
                ledger.warehouse_id == tx.warehouse_id,
            ),
        ).filter(
            or_(
                and_(tx.transaction_type == "in", tx.quantity > 0),
                and_(tx.transaction_type == "out", tx.quantity < 0),
            )
        )
    return (
        query.join(Product, and_(Product.id == base.product_id, Product.tenant_id == tenant))
        .join(Warehouse, and_(Warehouse.id == base.warehouse_id, Warehouse.tenant_id == tenant))
        .outerjoin(
            location,
            and_(
                location.id == base.location_id,
                location.tenant_id == tenant,
                location.warehouse_id == base.warehouse_id,
            ),
        )
        .filter(base.tenant_id == tenant, or_(base.location_id.is_(None), location.id.is_not(None)))
    )


def _row(row):
    data = dict(row._mapping)
    if "transaction_type" in data:
        data["kind"] = "putaway" if data.pop("transaction_type") == "in" else "pick"
        data["quantity"] = abs(data["quantity"])
    return {
        key: format(value, "f") if isinstance(value, Decimal) else value
        for key, value in data.items()
    }


def inventory_page(
    tenant, *, movements, page, per_page, warehouse_id=None, location_id=None, keyword=None
):
    with owned_tenant_scope(tenant), get_db() as db:
        model = InventoryTransaction if movements else InventoryLedger
        query = _inventory_rows(db, tenant, movements=movements)
        if warehouse_id is not None:
            query = query.filter(model.warehouse_id == warehouse_id)
        if location_id is not None:
            query = query.filter(model.location_id == location_id)
        if keyword:
            query = query.filter(
                or_(
                    Product.name.icontains(keyword, autoescape=True),
                    Product.model_number.icontains(keyword, autoescape=True),
                )
            )
        total = query.count()
        rows = query.order_by(model.id.desc()).limit(per_page).offset((page - 1) * per_page)
        return {
            "data": [_row(row) for row in rows],
            "total": total,
            "page": page,
            "per_page": per_page,
        }


def inventory_row(tenant, identity, *, movements):
    with owned_tenant_scope(tenant), get_db() as db:
        model = InventoryTransaction if movements else InventoryLedger
        row = (
            _inventory_rows(db, tenant, movements=movements)
            .filter(model.id == identity)
            .one_or_none()
        )
        if row is None:
            raise HTTPException(404, "未找到该企业可用的 ERP 库存记录")
        return _row(row)


def stock_directory(tenant, warehouse_id=None):
    with owned_tenant_scope(tenant):
        service = InventoryService()
        rows = (
            service.get_warehouses()
            if warehouse_id is None
            else service.get_storage_locations(warehouse_id)
        )
        return {
            "data": [
                {key: row.get(key) for key in ("id", "code", "name", "status")}
                for row in rows["data"]
            ]
        }


def _count_params(tenant, ledger_id, actual, actor):
    stock = inventory_row(tenant, ledger_id, movements=False)
    return {
        "ledger_id": ledger_id,
        "product_id": stock["product_id"],
        "warehouse_id": stock["warehouse_id"],
        "batch_no": stock["batch_no"],
        "location_id": stock["location_id"],
        "actual_quantity": actual,
        "operator": actor[1],
    }


def count_preview(tenant, actor, ledger_id, actual):
    with owned_tenant_scope(tenant):
        params = _count_params(tenant, ledger_id, actual, actor)
        result = InventoryService().inventory_count(**params)
    if not result["success"]:
        raise HTTPException(409, result.get("error_code") or "盘点预览失败，请核对库存")
    data = result["data"]
    return {
        "book_quantity": data["book_quantity_exact"],
        "actual_quantity": data["actual_quantity_exact"],
        "diff": data["diff_exact"],
        "baseline_version": data["baseline_version"],
    }


def count_confirm(request, tenant, actor, ledger_id, actual, baseline, request_id):
    from starlette.datastructures import MutableHeaders

    from app.fastapi_routes.tools_execute import run_tools_execute_agent

    # Approval and recovery recheck the captured session's WMS entitlement.
    scope = {**request.scope, "headers": list(request.scope["headers"])}
    MutableHeaders(scope=scope)["X-XCAGI-Active-Mod-Id"] = MOD_ID
    with owned_tenant_scope(tenant):
        params = _count_params(tenant, ledger_id, actual, actor)
        params.update(confirmed=True, expected_baseline_version=baseline)
        return run_tools_execute_agent(
            request=Request(scope),
            body={
                "tool_id": "inventory",
                "action": "inventory_count",
                "params": params,
                "request_id": str(request_id),
            },
            route_path=f"/api/mod/{MOD_ID}/stock/{ledger_id}/count",
        )
