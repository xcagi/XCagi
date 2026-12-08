"""Quality inspections mounted by the verified MOD loader."""

from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi import Path as PathParameter
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints, model_validator

from app.mod_sdk.host_services import resolve_session_user
from app.mod_sdk.mods_bus import import_mod_backend_py
from app.mod_sdk.owner_workspace import get_user_permissions, owner_workspace
from app.mod_sdk.runtime_frontend import authorized_install

MOD_ID = "xcagi-qms"
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
Quantity = Annotated[int, Field(strict=True, ge=0, le=10**9)]
PositiveQuantity = Annotated[int, Field(strict=True, ge=1, le=10**9)]
InspectionId = Annotated[int, PathParameter(ge=1, le=2**63 - 1)]
Status = Literal[
    "pending", "accepted", "nonconforming", "contained", "awaiting_verification", "closed"
]


class Submission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID


class NewInspection(Submission):
    stage: Literal["incoming", "process", "final"]
    batch_no: Label
    product: Label
    standard: Note
    lot_size: PositiveQuantity
    sample_size: PositiveQuantity
    accept_limit: Quantity

    @model_validator(mode="after")
    def validate_plan(self):
        if self.sample_size > self.lot_size or self.accept_limit > self.sample_size:
            raise ValueError("抽样数不能超过批量，允收不合格品数不能超过抽样数")
        return self


class Action(Submission):
    expected_version: Annotated[int, Field(strict=True, ge=1, le=2**63 - 1)]


class Inspect(Action):
    action: Literal["inspect"]
    defective_qty: Quantity
    note: Note


class Contain(Action):
    action: Literal["contain"]
    note: Note


class Correct(Action):
    action: Literal["correct"]
    root_cause: Note
    corrective_action: Note


class Verify(Action):
    action: Literal["verify"]
    effective: StrictBool
    note: Note
    disposition: (
        Literal["release_after_rework", "return_to_supplier", "scrap", "concession"] | None
    ) = None

    @model_validator(mode="after")
    def validate_disposition(self):
        if self.effective and self.disposition is None:
            raise ValueError("结案前请选择批次处置结论")
        if not self.effective and "disposition" in self.model_fields_set:
            raise ValueError("验证未通过时不能作出最终处置结论")
        return self


InspectionAction = Annotated[Inspect | Contain | Correct | Verify, Field(discriminator="action")]


def _access(request, *, write=False):
    _, _, owner = authorized_install(request, MOD_ID)
    user = resolve_session_user(request)
    tenant = getattr(user, "tenant_id", None)
    user_id = getattr(user, "id", None)
    if type(tenant) is not int or tenant < 1 or type(user_id) is not int or user_id < 1:
        raise HTTPException(403, "质量管理需要已绑定企业的具名账号")
    if owner != f"tenant:{tenant}":
        raise HTTPException(403, "当前会话的企业归属与账号不一致")
    permissions = get_user_permissions(user)
    if "qms.view" not in permissions or (write and "qms.edit" not in permissions):
        raise HTTPException(403, "当前账号缺少质量管理权限")
    workspace = owner_workspace(MOD_ID, owner_id=owner)
    workspace.root.mkdir(parents=True, exist_ok=True)
    return (
        workspace.file_path("inspections.sqlite3"),
        (user_id, str(user.username or user_id)),
        "qms.edit" in permissions,
    )


def _service():
    return import_mod_backend_py(str(Path(__file__).resolve().parents[1]), MOD_ID, "inspections")


def register_fastapi_routes(app, mod_id: str) -> None:
    if mod_id != MOD_ID:
        raise ValueError("质量管理模块身份不符")
    service = _service()
    router = APIRouter(prefix=f"/api/mod/{MOD_ID}", tags=["qms"])

    @router.get("/inspections")
    def inspections(
        request: Request,
        status: Status | None = None,
        q: str = Query("", max_length=200),
        page: int = Query(1, ge=1, le=10**7),
        per_page: int = Query(30, ge=1, le=100),
    ):
        path, _, can_edit = _access(request)
        with service.database(path) as db:
            return {
                **service.list_page(db, status, q.strip(), page, per_page),
                "can_edit": can_edit,
            }

    @router.get("/inspections/{inspection_id}")
    def inspection(request: Request, inspection_id: InspectionId):
        path, _, _ = _access(request)
        with service.database(path) as db:
            return service.receipt(db, inspection_id)

    @router.post("/inspections", status_code=201)
    def create(request: Request, body: NewInspection):
        path, actor, _ = _access(request, write=True)
        with service.database(path, write=True) as db:
            return service.create(db, body, actor)

    @router.post("/inspections/{inspection_id}/actions")
    def action(request: Request, inspection_id: InspectionId, body: InspectionAction):
        path, actor, _ = _access(request, write=True)
        with service.database(path, write=True) as db:
            return service.transition(db, inspection_id, body, actor)

    app.include_router(router)


def verify_delivery(request: Request):
    path, _, _ = _access(request)
    service = _service()
    with service.database(path) as db:
        page = service.list_page(db, None, "", 1, 1)
        passed = isinstance(page["data"], list) and page["total"] >= 0
    return {"passed": passed, "observations": {"inspection_register_readable": passed}}
