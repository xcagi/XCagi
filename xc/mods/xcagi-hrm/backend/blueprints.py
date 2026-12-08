"""HRM HTTP adapter mounted by the installed Mod."""

from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi import Path as PathParameter
from pydantic import BaseModel, ConfigDict, StrictBool, StringConstraints

from app.mod_sdk.hrm_workspace import hrm_actor, roster_session
from app.mod_sdk.mods_bus import import_mod_backend_py

EmployeeId = Annotated[int, PathParameter(ge=1, le=2**63 - 1)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Revision = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    reason: Reason
    confirmed: StrictBool


class Onboard(Change):
    employee_name: Name
    employee_no: Name
    department: Name
    position: Name


class Offboard(Change):
    revision: Revision


class Transfer(Offboard):
    department: Name
    position: Name


def _personnel():
    return import_mod_backend_py(str(Path(__file__).resolve().parents[1]), "xcagi-hrm", "personnel")


def apply_change(service, request, action, employee_id, body):
    actor = hrm_actor(request, write=True)
    if not body.confirmed:
        raise HTTPException(422, "请确认本次人事变更已获人工决定")
    with roster_session(write=True) as conn:
        result = service.change(conn, actor, action, employee_id, body.model_dump(mode="json"))
    return {"success": True, "data": result}


def register_fastapi_routes(app, mod_id):
    if mod_id != "xcagi-hrm":
        raise ValueError("HRM 模块身份不符")
    service = _personnel()
    router = APIRouter(prefix="/api/mod/xcagi-hrm", tags=["hrm"])

    @router.get("/summary")
    def summary(request: Request):
        actor = hrm_actor(request)
        with roster_session() as conn:
            data = service.summary(conn, actor.owner)
        return {"success": True, "data": {**data, "can_manage": actor.can_manage}}

    @router.get("/departments")
    def departments(request: Request):
        actor = hrm_actor(request)
        with roster_session() as conn:
            return {"success": True, "data": service.list_departments(conn, actor.owner)}

    @router.get("/employees")
    def employees(
        request: Request,
        q: str = Query("", max_length=200),
        status: Literal["all", "active", "departed"] = "all",
        page: int = Query(1, ge=1, le=2_147_483_647),
        page_size: int = Query(30, ge=1, le=100),
    ):
        actor = hrm_actor(request)
        with roster_session() as conn:
            data = service.list_employees(conn, actor.owner, q, status, page, page_size)
            return {"success": True, "data": data}

    @router.get("/employees/{employee_id:int}/history")
    def history(request: Request, employee_id: EmployeeId):
        actor = hrm_actor(request)
        with roster_session() as conn:
            return {"success": True, "data": service.history(conn, actor.owner, employee_id)}

    @router.post("/employees")
    def onboard(request: Request, body: Onboard):
        return apply_change(service, request, "onboard", None, body)

    @router.post("/employees/{employee_id:int}/transfer")
    def transfer(request: Request, employee_id: EmployeeId, body: Transfer):
        return apply_change(service, request, "transfer", employee_id, body)

    @router.post("/employees/{employee_id:int}/offboard")
    def offboard(request: Request, employee_id: EmployeeId, body: Offboard):
        return apply_change(service, request, "offboard", employee_id, body)

    app.include_router(router)


def mod_init():
    """Roster storage is initialized by the host in its shared database."""


def verify_delivery(request: Request):
    service = _personnel()
    actor = hrm_actor(request)
    with roster_session() as conn:
        employees = service.list_employees(conn, actor.owner, "", "all", 1, 1)
        totals = service.summary(conn, actor.owner)
        passed = employees["total"] == totals["active"] + totals["departed"]
    return {"passed": passed, "observations": {"owner_directory_reconciled": passed}}
