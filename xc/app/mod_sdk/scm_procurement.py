"""Hand a confirmed SCM shortage to the existing ERP purchase execution chain."""

from decimal import Decimal
from uuid import UUID

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import or_, select
from starlette.datastructures import MutableHeaders

from app.db.models import Supplier
from app.db.session import get_db
from app.fastapi_routes.tools_execute import run_tools_execute_agent
from app.infrastructure.tenant_scope import owned_tenant_scope
from app.mod_sdk.scm_workspace import MOD_ID, access_tenant, require_active_warehouse, supply_plan


def list_suppliers(request: Request, q: str):
    tenant = access_tenant(request, for_draft=True)
    query = select(Supplier.id, Supplier.name, Supplier.code).where(
        Supplier.tenant_id == tenant, Supplier.status == "active"
    )
    if term := q.strip():
        query = query.where(
            or_(
                Supplier.name.icontains(term, autoescape=True),
                Supplier.code.icontains(term, autoescape=True),
            )
        )
    with owned_tenant_scope(tenant), get_db() as db:
        rows = db.execute(query.order_by(Supplier.name, Supplier.id).limit(30)).mappings()
        return {"data": [dict(row) for row in rows]}


def _new_purchase_unit(tenant, product_id, supplier_id, warehouse_id, quantity):
    with owned_tenant_scope(tenant), get_db() as db:
        require_active_warehouse(db, tenant, warehouse_id)
        supplier = db.scalar(
            select(Supplier.id).where(
                Supplier.tenant_id == tenant,
                Supplier.id == supplier_id,
                Supplier.status == "active",
            )
        )
        if supplier is None:
            raise HTTPException(404, "当前企业没有此启用的供应商")
        rows = supply_plan(db, tenant, product_id=product_id, per_page=1)["data"]
        if (
            not rows
            or rows[0]["net_quantity"] is None
            or Decimal(rows[0]["net_quantity"]) != quantity
        ):
            raise HTTPException(409, "补货建议已变化或计量单位待核对，请刷新后重新确认")
        unit = rows[0]["unit"]
        if not unit:
            raise HTTPException(409, "请设置商品计量单位后重新确认")
        return unit


def submit_draft(
    request: Request,
    product_id: int,
    supplier_id: int,
    warehouse_id: int,
    quantity: Decimal,
    unit_price: Decimal,
    request_id: UUID,
):
    tenant = access_tenant(request, for_draft=True)
    # Tutorial writes use a shadow tenant in the ERP executor. Never take their
    # source documents from the live company being viewed here.
    if getattr(request.state, "tutorial_active", False):
        raise HTTPException(409, "请退出演示环境后提交企业采购草稿")
    if quantity * unit_price >= Decimal("9999999999999999.995"):
        raise HTTPException(422, "本行金额超出 ERP 采购金额范围")
    # Bind queued work to this installed module even when the desktop client
    # supplies no active-module header. The executor checks the session grant again.
    scope = dict(request.scope)
    scope["headers"] = list(request.scope["headers"])
    MutableHeaders(scope=scope)["X-XCAGI-Active-Mod-Id"] = MOD_ID

    # A retry uses the unit captured at admission, even if the plan no longer contains this SKU.
    def purchase_params(original):
        if original is None:
            unit = _new_purchase_unit(tenant, product_id, supplier_id, warehouse_id, quantity)
        else:
            lines = original.get("items")
            if not isinstance(lines, list) or len(lines) != 1 or not isinstance(lines[0], dict):
                raise ValueError("原采购明细待核对")
            unit = lines[0].get("unit")
            if not unit:
                raise ValueError("原采购计量单位待核对")
        return {
            "supplier_id": supplier_id,
            "warehouse_id": warehouse_id,
            "items": [
                {
                    "product_id": product_id,
                    "unit": unit,
                    "quantity": format(quantity, ".4f"),
                    "unit_price": format(unit_price, ".4f"),
                }
            ],
            "remark": "SCM 净补货建议",
        }

    receipt, status = run_tools_execute_agent(
        request=Request(scope, receive=request.receive),
        body={
            "tool_id": "purchase",
            "action": "create_order",
            "request_id": str(request_id),
            "params": {},
        },
        route_path="/api/mod/xcagi-scm/drafts",
        prepare_params=purchase_params,
    )
    return JSONResponse(receipt, status_code=status)
