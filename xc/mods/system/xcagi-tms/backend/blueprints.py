"""Tenant-scoped transportation workspace mounted by the signed Mod loader."""

from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi import Path as PathParameter
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.mod_sdk.mods_bus import import_mod_backend_py
from app.mod_sdk.owner_workspace import owner_workspace, workspace_actor_permissions
from app.mod_sdk.runtime_frontend import authorized_install

MOD_ID = "xcagi-tms"
READ = "shipment.view"
CREATE = "shipment.create"
EDIT = "shipment.edit"

WaybillId = Annotated[int, PathParameter(ge=1, le=2**63 - 1)]
Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
OptionalLabel = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]
OptionalText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]
Status = Literal["planned", "dispatched", "in_transit", "exception", "signed", "cancelled"]


class NewWaybill(BaseModel):
    model_config = ConfigDict(extra="forbid")
    waybill_no: Code
    origin: Label
    destination: Label
    cargo: Description
    source_ref: OptionalLabel = ""


class WaybillAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(strict=True, ge=1, le=2**63 - 2)
    action: Literal["dispatch", "depart", "exception", "resolve", "sign", "cancel"]
    carrier: OptionalLabel = ""
    vehicle: OptionalLabel = ""
    recipient: OptionalLabel = ""
    proof_ref: OptionalText = ""
    note: OptionalText = ""

    @model_validator(mode="after")
    def check_evidence(self):
        required = {
            "dispatch": {"carrier", "vehicle"},
            "depart": set(),
            "cancel": {"note"},
            "exception": {"note"},
            "resolve": {"note"},
            "sign": {"recipient", "proof_ref"},
        }[self.action]
        supplied = {
            k for k, v in self.model_dump(exclude={"expected_version", "action"}).items() if v
        }
        if required != supplied:
            raise ValueError("操作所需的凭据字段不完整或包含无关字段")
        return self


def _access(request: Request, *required: str):
    _, _, owner = authorized_install(request, MOD_ID)
    user, permissions = workspace_actor_permissions(request)
    tenant = getattr(user, "tenant_id", None)
    if type(tenant) is not int or tenant < 1 or owner != f"tenant:{tenant}":
        raise HTTPException(403, "运输工作台须绑定当前企业")
    if type(user.id) is not int or user.id < 1:
        raise HTTPException(403, "运单操作须使用具名账号")
    if not permissions.issuperset({READ, *required}):
        raise HTTPException(403, "当前账号缺少运单操作权限")
    path = owner_workspace(MOD_ID, owner_id=owner).file_path("waybills.sqlite3")
    return path, (user.id, str(user.username or user.id)), permissions


def _service():
    return import_mod_backend_py(str(Path(__file__).resolve().parents[1]), MOD_ID, "waybills")


def register_fastapi_routes(app, mod_id):
    if mod_id != MOD_ID:
        raise ValueError("运输管理模块身份不符")
    service = _service()
    router = APIRouter(prefix=f"/api/mod/{MOD_ID}", tags=[MOD_ID])

    @router.get("/waybills")
    def waybills(
        request: Request,
        status: Status | None = None,
        q: str = Query("", max_length=200),
        page: int = Query(1, ge=1, le=10**7),
        per_page: int = Query(30, ge=1, le=100),
    ):
        path, _, permissions = _access(request)
        with service.database(path) as db:
            return {
                **service.list_page(db, status, q, page, per_page),
                "can_create": CREATE in permissions,
                "can_edit": EDIT in permissions,
            }

    @router.get("/waybills/{waybill_id}")
    def detail(request: Request, waybill_id: WaybillId):
        path, _, _ = _access(request)
        with service.database(path) as db:
            return service.detail(db, waybill_id)

    @router.post("/waybills", status_code=201)
    def create(request: Request, body: NewWaybill):
        path, actor, _ = _access(request, CREATE)
        with service.database(path, write=True) as db:
            return service.create(db, body, actor)

    @router.post("/waybills/{waybill_id}/actions")
    def handle_action(request: Request, waybill_id: WaybillId, body: WaybillAction):
        path, actor, _ = _access(request, EDIT)
        with service.database(path, write=True) as db:
            return service.transition(db, waybill_id, body, actor)

    app.include_router(router)


def mod_init():
    """Storage is initialized in the authenticated tenant's own workspace."""


def verify_delivery(request: Request):
    path, _, _ = _access(request)
    service = _service()
    with service.database(path) as db:
        page = service.list_page(db, None, "", 1, 1)
    readable = isinstance(page["data"], list)
    return {"passed": readable, "observations": {"waybill_register_readable": readable}}
