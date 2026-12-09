"""OA forms and routes, backed by the host's approval workspace."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.mod_sdk import oa_workspace as oa

MOD_ID = "xcagi-oa"
Kind = Literal["oa_leave", "oa_travel", "oa_expense", "oa_seal"]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
Day = Annotated[str, StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}$")]


class Form(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Period(Form):
    start_date: Day
    end_date: Day

    @model_validator(mode="after")
    def check_dates(self):
        if date.fromisoformat(self.end_date) < date.fromisoformat(self.start_date):
            raise ValueError("结束日期不能早于开始日期")
        return self


class Leave(Period):
    leave_type: ShortText


class Travel(Period):
    destination: ShortText


class Expense(Form):
    category: ShortText
    expense_date: Day
    amount: Decimal = Field(gt=0, max_digits=14, decimal_places=2, allow_inf_nan=False)

    @model_validator(mode="after")
    def check_date_and_amount(self):
        date.fromisoformat(self.expense_date)
        self.amount = self.amount.quantize(Decimal("0.01"))
        return self


class Seal(Form):
    document_name: ShortText
    seal_type: ShortText
    copies: int = Field(strict=True, gt=0, le=10**6)


class Submission(Form):
    flow_key: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    business_type: Kind
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
    description: Reason
    idempotency_key: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)
    ]
    business_data: dict

    @model_validator(mode="after")
    def validate_business_data(self):
        forms = {"oa_leave": Leave, "oa_travel": Travel, "oa_expense": Expense, "oa_seal": Seal}
        self.business_data = (
            forms[self.business_type].model_validate(self.business_data).model_dump(mode="json")
        )
        return self


class Flow(Form):
    business_type: Kind
    flow_name: ShortText
    reviewer_id: int = Field(strict=True, gt=0, le=2**63 - 1)


class DisableFlow(Form):
    is_active: Literal[False]


class Opinion(Form):
    opinion: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] = "同意"


class Rejection(Form):
    reason: Reason


def register_fastapi_routes(app, mod_id: str):
    if mod_id != MOD_ID:
        raise ValueError("OA 模块标识不匹配")
    router = APIRouter(prefix=f"/api/mod/{MOD_ID}")

    @router.get("/flows")
    def flows(request: Request, business_type: Kind | None = None):
        return oa.flows(request, business_type)

    @router.get("/reviewers")
    def reviewers(request: Request):
        return oa.reviewers(request)

    @router.post("/flows")
    def create_flow(request: Request, body: Flow):
        return oa.create_flow(request, body.business_type, body.flow_name, body.reviewer_id)

    @router.patch("/flows/{flow_id:int}/active")
    def disable(flow_id: int, request: Request, body: DisableFlow):
        return oa.disable_flow(request, flow_id)

    @router.post("/requests")
    def submit(request: Request, body: Submission):
        return oa.submit(request, body.model_dump())

    @router.get("/requests")
    def list_requests(
        request: Request,
        queue: Literal["initiated", "pending", "reviewed"] = "initiated",
        page: int = Query(1, ge=1, le=10**7),
        page_size: int = Query(20, ge=1, le=100),
    ):
        return oa.list_requests(request, queue, page, page_size)

    @router.get("/requests/{request_id:int}")
    def detail(request_id: int, request: Request):
        return oa.detail(request, request_id)

    @router.post("/requests/{request_id:int}/approve")
    def approve(request_id: int, request: Request, body: Opinion):
        return oa.decide(request, request_id, "approve", body.model_dump())

    @router.post("/requests/{request_id:int}/reject")
    def reject(request_id: int, request: Request, body: Rejection):
        return oa.decide(request, request_id, "reject", body.model_dump())

    @router.post("/requests/{request_id:int}/withdraw")
    def withdraw(request_id: int, request: Request, body: Form):
        return oa.decide(request, request_id, "withdraw", {})

    app.include_router(router)


def verify_delivery(request: Request):
    data = oa.list_requests(request, "initiated", 1, 1)
    available = oa.flows(request, None)
    observations = {
        "approval_ledger_readable": isinstance(data["data"], list),
        "flow_catalog_readable": isinstance(available["data"], list),
    }
    return {"passed": all(observations.values()), "observations": observations}


def mod_init():
    """The host owns approval storage and migrations."""
