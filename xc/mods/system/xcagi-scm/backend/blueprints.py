"""Installed SCM workspace routes over the host ERP contract."""

from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from app.mod_sdk.scm_workspace import MOD_ID, list_warehouses, read_open_orders, read_plan

RecordID = Annotated[int, Field(gt=0, lt=2**63)]
Page = Annotated[int, Query(ge=1, le=10**7)]
PageSize = Annotated[int, Query(ge=1, le=100)]


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    product_id: RecordID
    supplier_id: RecordID
    warehouse_id: RecordID
    quantity: Decimal = Field(gt=0, decimal_places=4, max_digits=18, allow_inf_nan=False)
    unit_price: Decimal = Field(ge=0, decimal_places=4, max_digits=18, allow_inf_nan=False)


def register_fastapi_routes(app, mod_id):
    if mod_id != MOD_ID:
        raise ValueError("SCM 模块身份不符")
    router = APIRouter(prefix=f"/api/mod/{MOD_ID}", tags=["scm"])

    @router.get("/plan")
    def plan(request: Request, page: Page = 1, per_page: PageSize = 30):
        return read_plan(request, page=page, per_page=per_page)

    @router.get("/products/{product_id}/open-orders")
    def order_lines(
        request: Request, product_id: RecordID, page: Page = 1, per_page: PageSize = 30
    ):
        return read_open_orders(request, product_id, page=page, per_page=per_page)

    @router.get("/warehouses")
    def warehouses(request: Request, q: str = Query("", max_length=200)):
        return list_warehouses(request, q)

    @router.get("/suppliers")
    def suppliers(request: Request, q: str = Query("", max_length=200)):
        from app.mod_sdk.scm_procurement import list_suppliers

        return list_suppliers(request, q)

    @router.post("/drafts")
    def draft(request: Request, payload: Draft):
        from app.mod_sdk.scm_procurement import submit_draft

        return submit_draft(request, **payload.model_dump())

    app.include_router(router)


def mod_init():
    """The ERP host owns business data and schema migrations."""


def verify_delivery(request: Request):
    result = read_plan(request, page=1, per_page=1)
    observed = {"erp_plan_readable": result["success"] and isinstance(result["data"], list)}
    return {"passed": all(observed.values()), "observations": observed}
