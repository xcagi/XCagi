"""Verified optional CRM package. Its API uses the same tenant and ERP customers as the core."""

from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi import Path as PathParameter
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.mod_sdk.crm_workspace import CrmCore, CrmError, actor_access, crm_session
from app.mod_sdk.host_services import resolve_session_user
from app.mod_sdk.mods_bus import import_mod_backend_py
from app.mod_sdk.owner_workspace import owner_workspace

MOD_ID = "xcagi-crm-after-sales"
TicketId = Annotated[int, PathParameter(ge=1, le=2**63 - 1)]
Status = Literal["open", "processing", "resolved", "closed"]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


class NewTicket(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    customer_id: int = Field(ge=1, le=2**63 - 1)
    subject: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    description: Text
    priority: Literal["normal", "urgent"] = "normal"


class TicketAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1, le=2**63 - 1)
    status: Status
    note: Text
    satisfaction: Literal["satisfied", "neutral", "dissatisfied"] | None = None


def _database_path(tenant_id):
    workspace = owner_workspace(MOD_ID, owner_id=f"tenant:{tenant_id}")
    workspace.root.mkdir(parents=True, exist_ok=True)
    return workspace.file_path("tickets.sqlite3")


def _actor(request):
    user = resolve_session_user(request)
    if user is None or type(user.id) is not int or user.id < 1:
        raise HTTPException(403, "工单操作需要具名账号")
    return (user.id, str(user.username or user.id))


def register_fastapi_routes(app, mod_id):
    if mod_id != MOD_ID:
        raise ValueError("售后工单扩展身份不符")
    service = import_mod_backend_py(str(Path(__file__).resolve().parents[1]), MOD_ID, "tickets")
    router = APIRouter(prefix=f"/api/mod/{MOD_ID}")

    @router.get("/customers")
    def customers(request: Request, q: str = Query("", max_length=200)):
        tenant, _ = actor_access(request, "customer.view", addon=MOD_ID)
        with crm_session(tenant) as db:
            return CrmCore(db, tenant).list_records("customers", page=1, per_page=30, q=q)

    @router.get("/tickets")
    def tickets(
        request: Request,
        status: Status | None = None,
        page: int = Query(1, ge=1, le=10**7),
        per_page: int = Query(30, ge=1, le=100),
    ):
        tenant, permissions = actor_access(request, "customer.view", addon=MOD_ID)
        with service.database(_database_path(tenant)) as db:
            return {
                **service.list_page(db, status, page, per_page),
                "can_edit": "customer.edit" in permissions,
            }

    @router.get("/tickets/{ticket_id}")
    def ticket(request: Request, ticket_id: TicketId):
        tenant, _ = actor_access(request, "customer.view", addon=MOD_ID)
        with service.database(_database_path(tenant)) as db:
            return service.receipt(db, ticket_id)

    @router.post("/tickets", status_code=201)
    def open_ticket(request: Request, body: NewTicket):
        tenant, _ = actor_access(request, "customer.view", "customer.edit", addon=MOD_ID)
        actor = _actor(request)
        with crm_session(tenant) as db:
            try:
                customer = CrmCore(db, tenant).get_record("customers", body.customer_id)
            except CrmError as exc:
                raise HTTPException(exc.status, str(exc)) from exc
        with service.database(_database_path(tenant), write=True) as db:
            return service.create(db, body, customer["customer_name"], actor)

    @router.post("/tickets/{ticket_id}/actions")
    def record_action(request: Request, ticket_id: TicketId, body: TicketAction):
        tenant, _ = actor_access(request, "customer.view", "customer.edit", addon=MOD_ID)
        actor = _actor(request)
        with service.database(_database_path(tenant), write=True) as db:
            return service.transition(db, ticket_id, body, actor)

    app.include_router(router)
