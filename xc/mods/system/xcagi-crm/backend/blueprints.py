"""CRM workspace HTTP adapter, mounted exclusively by the Mod loader."""

from contextlib import contextmanager
from typing import Literal

from fastapi import APIRouter, Body, HTTPException, Query, Request

from app.mod_sdk.crm_workspace import (
    CrmCore,
    CrmError,
    actor_access,
    crm_session,
    read_screening,
    screen_inquiry,
    update_customer,
)

Resource = Literal["leads", "customers", "contacts", "opportunities", "followups"]
VIEW = "customer.view"
EDIT = "customer.edit"
QUOTE = "tool.sales.create_order"


@contextmanager
def workspace(request: Request, *permissions: str):
    tenant, codes = actor_access(request, VIEW, *permissions)
    try:
        with crm_session(tenant) as db:
            yield CrmCore(db, tenant), codes
    except CrmError as exc:
        raise HTTPException(
            status_code=exc.status, detail=getattr(exc, "detail", str(exc))
        ) from exc


def register_fastapi_routes(app, mod_id: str) -> None:
    if mod_id != "xcagi-crm":
        raise ValueError("CRM 模块身份不符")
    router = APIRouter(prefix="/api/mod/xcagi-crm", tags=["crm"])

    @router.get("/summary")
    def summary(request: Request):
        with workspace(request) as (crm, codes):
            return {
                "success": True,
                "data": crm.summary(),
                "permissions": {"edit": EDIT in codes, "quote": {EDIT, QUOTE} <= codes},
            }

    @router.post("/lead-screenings")
    def screening(
        request: Request,
        industry: str = Query(min_length=1, max_length=80),
        source_run_id: str = Query(min_length=1, max_length=160),
        source_call_id: str = Query(min_length=1, max_length=160),
    ):
        with workspace(request, EDIT) as (crm, _):
            data = screen_inquiry(request, crm, industry, source_run_id, source_call_id)
            return {"success": True, "data": data}

    @router.get("/lead-screenings/{screening_id}")
    def screening_receipt(screening_id: str, request: Request):
        with workspace(request, EDIT) as (crm, _):
            return {"success": True, "data": read_screening(request, crm, screening_id)}

    @router.get("/{resource}")
    def records(
        resource: Resource,
        request: Request,
        page: int = Query(1, ge=1),
        per_page: int = Query(30, ge=1, le=100),
        q: str = Query("", max_length=200),
        customer_id: int | None = Query(None, gt=0),
        opportunity_id: int | None = Query(None, gt=0),
        lead_id: int | None = Query(None, gt=0),
    ):
        with workspace(request) as (crm, _):
            result = crm.list_records(
                resource,
                page=page,
                per_page=per_page,
                q=q,
                customer_id=customer_id,
                opportunity_id=opportunity_id,
                lead_id=lead_id,
            )
            return {"success": True, **result}

    @router.get("/{resource}/{record_id:int}")
    def record(resource: Resource, record_id: int, request: Request):
        with workspace(request) as (crm, _):
            return {"success": True, "data": crm.get_record(resource, record_id)}

    @router.post("/{resource}")
    def create(resource: Resource, request: Request, payload: dict = Body(...)):
        with workspace(request, EDIT) as (crm, _):
            return {"success": True, "data": crm.create(resource, payload)}

    @router.patch("/{resource}/{record_id:int}")
    def edit(resource: Resource, record_id: int, request: Request, payload: dict = Body(...)):
        if resource == "customers":
            return update_customer(request, record_id, payload)
        with workspace(request, EDIT) as (crm, _):
            return {"success": True, "data": crm.update_record(resource, record_id, payload)}

    @router.post("/leads/{record_id:int}/convert")
    def convert(record_id: int, request: Request, payload: dict = Body(...)):
        with workspace(request, EDIT) as (crm, _):
            return {"success": True, "data": crm.convert_lead(record_id, payload)}

    @router.post("/followups/{record_id:int}/complete")
    def complete(record_id: int, request: Request):
        with workspace(request, EDIT) as (crm, _):
            return {"success": True, "data": crm.complete_followup(record_id)}

    @router.post("/opportunities/{record_id:int}/stage")
    def stage(record_id: int, request: Request, payload: dict = Body(...)):
        with workspace(request, EDIT) as (crm, codes):
            data = crm.advance_opportunity(
                record_id, payload, allow_quote_cancellation=QUOTE in codes
            )
            return {"success": True, "data": data}

    @router.get("/opportunities/{record_id:int}/quotes")
    def quotes(record_id: int, request: Request):
        with workspace(request) as (crm, _):
            return {"success": True, **crm.list_quotes(record_id)}

    @router.get("/opportunities/{record_id:int}/quote")
    def current_quote(record_id: int, request: Request, settlement: bool = False):
        with workspace(request, *([QUOTE] if settlement else [])) as (crm, _):
            return {"success": True, "data": crm.get_quote(record_id, settlement=settlement)}

    @router.post("/opportunities/{record_id:int}/quotes/{version:int}/confirm")
    def confirm(record_id: int, version: int, request: Request, payload: dict = Body(...)):
        with workspace(request, EDIT, QUOTE) as (crm, _):
            return {"success": True, "data": crm.confirm_quote(record_id, version, binding=payload)}

    @router.post("/opportunities/{record_id:int}/quote")
    def quote(record_id: int, request: Request, payload: dict = Body(...)):
        with workspace(request, EDIT, QUOTE) as (crm, _):
            return {"success": True, "data": crm.quote_opportunity(record_id, payload)}

    app.include_router(router)


def mod_init():
    """The host manages migrations and business storage."""


def verify_delivery(request: Request):
    """Read through the real tenant-scoped models, disclosing no customer counts or details."""
    with workspace(request) as (crm, _):
        summary = crm.summary()
        customers = crm.list_records("customers", per_page=1)
        observed = {
            "dashboard_readable": "open_opportunities" in summary and "due_followups" in summary,
            "customer_directory_readable": isinstance(customers["data"], list),
        }
    return {"passed": all(observed.values()), "observations": observed}
