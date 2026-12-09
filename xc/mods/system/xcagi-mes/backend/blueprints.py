"""HTTP entry points for the signed MES system Mod."""

from typing import Annotated, Literal

from fastapi import APIRouter, FastAPI, HTTPException, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.mod_sdk.mes_workspace import (
    MOD_ID,
    active_warehouses,
    list_work_reports,
    record_work_report,
    workspace,
)

Status = Literal["draft", "confirmed", "in_progress", "done", "cancelled"]
Page = Annotated[int, Query(ge=1, le=2147483647)]
PageSize = Annotated[int, Query(ge=1, le=100)]
OrderId = Annotated[int, Path(ge=1)]
PositiveInt = Annotated[int, Field(strict=True, ge=1, le=2147483647)]


class Posting(BaseModel):
    model_config = ConfigDict(extra="forbid")
    warehouse_id: PositiveInt


class MaterialPlan(Posting):
    bom_id: PositiveInt
    quantity: PositiveInt


class CreateOrder(MaterialPlan):
    order_no: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)]


ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]


class OperationReport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: ShortText
    operation: ShortText
    work_center: ShortText
    shift: ShortText
    good_quantity: PositiveInt


def checked(result: dict):
    if result.get("success"):
        return result
    message = result.get("message", "")
    if message == "工单不存在" or message == "BOM 不存在":
        raise HTTPException(404, message)
    if result.get("error_code") == "storage_error" or result.get("code") == "storage_error":
        raise HTTPException(503, "生产台账暂时无法读取或更新，请刷新工单核对状态")
    # Only business validation messages are safe to expose to the desktop.
    if any(token in message for token in ("[SQL", "[parameters:", "Traceback", "sqlalchemy.")):
        raise HTTPException(503, "生产台账暂时无法读取或更新，请刷新工单核对状态")
    raise HTTPException(409, message or "工单操作未完成，请刷新核对")


def register_fastapi_routes(app: FastAPI, mod_id: str):
    if mod_id != MOD_ID:
        raise ValueError("MES 模块身份不符")
    router = APIRouter(prefix=f"/api/mod/{MOD_ID}", tags=["mes"])

    @router.get("/orders")
    def orders(
        request: Request, page: Page = 1, per_page: PageSize = 30, status: Status | None = None
    ):
        with workspace(request, "query_orders") as (service, _, permissions):
            result = checked(service.query_orders(status=status, page=page, per_page=per_page))
            return {**result, "permissions": permissions}

    @router.get("/orders/{order_id}")
    def order(request: Request, order_id: OrderId):
        with workspace(request, "query_orders") as (service, _, _permissions):
            return checked(service.get_order_execution(order_id))

    @router.get("/orders/{order_id}/reports")
    def reports(request: Request, order_id: OrderId, page: Page = 1, per_page: PageSize = 30):
        with workspace(request, "query_orders"):
            return checked(list_work_reports(order_id, page=page, per_page=per_page))

    @router.post("/orders/{order_id}/reports")
    def report(request: Request, order_id: OrderId, body: OperationReport):
        with workspace(request, "report") as (_service, operator, _permissions):
            return checked(record_work_report(order_id, operator=operator, **body.model_dump()))

    @router.get("/boms")
    def boms(request: Request, page: Page = 1, per_page: PageSize = 30):
        with workspace(request, "query_boms") as (service, _, _permissions):
            return checked(service.query_boms(status="active", page=page, per_page=per_page))

    @router.get("/warehouses")
    def warehouses(request: Request):
        with workspace(request, "query_orders"):
            return {"success": True, "data": active_warehouses()}

    @router.post("/preview")
    def preview(request: Request, body: MaterialPlan):
        with workspace(request, "preview_material_requirements") as (service, _, _permissions):
            return checked(service.preview_material_requirements(**body.model_dump()))

    @router.post("/orders")
    def create(request: Request, body: CreateOrder):
        with workspace(request, "create_order") as (service, _, _permissions):
            return checked(service.create_order(body.model_dump()))

    @router.post("/orders/{order_id}/confirm")
    def confirm(request: Request, order_id: OrderId):
        with workspace(request, "confirm_order") as (service, _, _permissions):
            return checked(service.confirm_order(order_id))

    @router.post("/orders/{order_id}/consume")
    def consume(request: Request, order_id: OrderId, body: Posting):
        with workspace(request, "consume") as (service, operator, _permissions):
            return checked(service.consume(order_id, body.warehouse_id, operator=operator))

    @router.post("/orders/{order_id}/finish")
    def finish(request: Request, order_id: OrderId, body: Posting):
        with workspace(request, "finish") as (service, operator, _permissions):
            return checked(service.finish(order_id, body.warehouse_id, operator=operator))

    app.include_router(router)


def mod_init():
    """The enterprise host owns the shared MRP tables."""


def verify_delivery(request: Request):
    with workspace(request, "query_orders") as (service, _, _permissions):
        observations = {
            "order_ledger_readable": checked(service.query_orders(per_page=1))["total"] >= 0,
            "bom_directory_readable": checked(service.query_boms(status="active", per_page=1))[
                "total"
            ]
            >= 0,
        }
    return {"passed": all(observations.values()), "observations": observations}
