"""Financial workspace HTTP adapter loaded from the installed FMS package."""

from datetime import date, datetime, time
from decimal import Decimal
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app.mod_sdk.fms_workspace import MOD_ID, finance_workspace, submit_voucher

Kind = Literal["revenue", "expense", "receivable", "payable", "receipt", "payment", "adjustment"]


class Voucher(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    request_id: UUID
    transaction_type: Kind
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    currency: str = Field(default="CNY", pattern=r"^[A-Z]{3}$")
    status: Literal["pending", "completed"] = "pending"
    description: str | None = Field(default=None, max_length=2000)
    counterparty_name: str | None = Field(default=None, max_length=128)
    due_date: date | None = None


def period(start_date: date | None = None, end_date: date | None = None):
    if start_date and end_date and start_date > end_date:
        raise HTTPException(422, "开始日期须早于或等于结束日期")
    return {
        "start_date": datetime.combine(start_date, time.min) if start_date else None,
        "end_date": datetime.combine(end_date, time.max) if end_date else None,
    }


def register_fastapi_routes(app, mod_id: str) -> None:
    if mod_id != MOD_ID:
        raise ValueError("FMS 模块身份不符")
    router = APIRouter(prefix=f"/api/mod/{MOD_ID}", tags=["fms"])

    @router.get("/dashboard")
    def dashboard(request: Request, dates: dict = Depends(period)):
        with finance_workspace(request) as (service, may_create):
            return {**service.get_dashboard(**dates), "permissions": {"create": may_create}}

    @router.get("/receivables")
    def receivables(
        request: Request,
        status: str | None = Query(None, max_length=20),
        page: int = Query(1, ge=1, le=1_000_000),
        per_page: int = Query(20, ge=1, le=100),
        dates: dict = Depends(period),
    ):
        with finance_workspace(request) as (service, _):
            return service.get_receivables(status=status, page=page, per_page=per_page, **dates)

    @router.get("/payables")
    def payables(
        request: Request,
        status: str | None = Query(None, max_length=20),
        page: int = Query(1, ge=1, le=1_000_000),
        per_page: int = Query(20, ge=1, le=100),
        dates: dict = Depends(period),
    ):
        with finance_workspace(request) as (service, _):
            return service.get_payables(status=status, page=page, per_page=per_page, **dates)

    @router.get("/transactions")
    def transactions(
        request: Request,
        transaction_type: Kind | None = None,
        status: str | None = Query(None, max_length=20),
        page: int = Query(1, ge=1, le=1_000_000),
        per_page: int = Query(20, ge=1, le=100),
        dates: dict = Depends(period),
    ):
        with finance_workspace(request) as (service, _):
            return service.list_transactions(
                transaction_type=transaction_type,
                status=status,
                page=page,
                per_page=per_page,
                **dates,
            )

    @router.post("/transactions")
    def create_transaction(request: Request, body: Voucher):
        params = body.model_dump(mode="json", exclude={"request_id"}, exclude_none=True)
        # The canonical capability schema requires a JSON number. Numeric(12,2)
        # values round-trip through its decimal-from-string validator.
        params["amount"] = float(body.amount)
        result, status = submit_voucher(request, str(body.request_id), params)
        return JSONResponse(result, status_code=status)

    app.include_router(router)


def mod_init():
    """The host owns storage and migrations."""


def verify_delivery(request: Request):
    with finance_workspace(request) as (service, _):
        dashboard = service.get_dashboard()
        vouchers = service.list_transactions(per_page=1)
        observed = {
            "dashboard_readable": dashboard.get("success") is True,
            "voucher_register_readable": vouchers.get("success") is True
            and isinstance(vouchers.get("data"), list),
        }
    return {"passed": all(observed.values()), "observations": observed}
