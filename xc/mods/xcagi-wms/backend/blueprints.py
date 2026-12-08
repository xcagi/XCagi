"""Tenant-scoped warehouse floor operations backed by committed ERP movements."""

from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request
from fastapi import Path as PathParam
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.mod_sdk import wms_workspace as erp
from app.mod_sdk.mods_bus import import_mod_backend_py
from app.mod_sdk.owner_workspace import owner_workspace

MOD_ID = "xcagi-wms"
ID = Annotated[int, Field(strict=True, ge=1, le=2**63 - 1)]
PathID = Annotated[int, PathParam(ge=1, le=2**63 - 1)]
Page = Annotated[int, Query(ge=1, le=10**7)]
PageSize = Annotated[int, Query(ge=1, le=100)]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
Quantity = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,14}(\.[0-9]{1,4})?$")]
Status = Literal["assigned", "reported", "exception", "closed", "cancelled"]


class Inputs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Dispatch(Inputs):
    request_id: UUID
    source_id: ID
    wave: ShortText
    assignee: ShortText


class Action(Inputs):
    expected_version: ID
    action: Literal["report", "rework", "close", "accept_shortage", "cancel", "reissue"]
    completed_quantity: Quantity | None = None
    reason: Reason | None = None
    handover_ref: ShortText | None = None
    wave: ShortText | None = None
    assignee: ShortText | None = None


class CountPreview(Inputs):
    actual_quantity: Quantity


class CountConfirmation(CountPreview):
    baseline_version: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
    request_id: UUID


def _service():
    return import_mod_backend_py(str(Path(__file__).resolve().parents[1]), MOD_ID, "tasks")


def _database(tenant, *, write=False):
    workspace = owner_workspace(MOD_ID, owner_id=f"tenant:{tenant}")
    workspace.root.mkdir(parents=True, exist_ok=True)
    return _service().database(workspace.file_path("tasks.sqlite3"), write=write)


def register_fastapi_routes(app, mod_id):
    if mod_id != MOD_ID:
        raise ValueError("WMS 安装包身份不匹配")
    router = APIRouter(prefix=f"/api/mod/{MOD_ID}")
    tasks = _service()

    @router.get("/sources")
    def sources(request: Request, page: Page = 1, per_page: PageSize = 20):
        tenant, _, can_edit = erp.access(request)
        result = erp.inventory_page(tenant, movements=True, page=page, per_page=per_page)
        with _database(tenant) as db:
            ids = tasks.task_ids_for_sources(db, (item["id"] for item in result["data"]))
        for item in result["data"]:
            item["task_id"] = ids.get(item["id"])
        return {**result, "can_edit": can_edit}

    @router.get("/tasks")
    def task_list(
        request: Request,
        status: Status | None = None,
        wave: ShortText | None = None,
        page: Page = 1,
        per_page: PageSize = 20,
    ):
        tenant, _, can_edit = erp.access(request)
        with _database(tenant) as db:
            return {**tasks.list_page(db, status, page, per_page, wave=wave), "can_edit": can_edit}

    @router.get("/tasks/{task_id}")
    def task(request: Request, task_id: PathID):
        tenant, _, _ = erp.access(request)
        with _database(tenant) as db:
            return tasks.receipt(db, task_id)

    @router.post("/tasks", status_code=201)
    def dispatch(request: Request, body: Dispatch):
        tenant, actor, _ = erp.access(request, edit=True)
        with _database(tenant) as db:
            previous = tasks.find_request(
                db, body.request_id, body.source_id, body.wave, body.assignee, actor
            )
            if previous is not None:
                return previous
        source = erp.inventory_row(tenant, body.source_id, movements=True)
        with _database(tenant, write=True) as db:
            return tasks.create(
                db,
                source,
                actor,
                wave=body.wave,
                assignee=body.assignee,
                request_id=body.request_id,
            )

    @router.post("/tasks/{task_id}/actions")
    def action(request: Request, task_id: PathID, body: Action):
        tenant, actor, _ = erp.access(request, edit=True)
        with _database(tenant, write=True) as db:
            return tasks.transition(db, task_id, body.model_dump(exclude_none=True), actor)

    @router.get("/warehouses")
    def warehouses(request: Request):
        tenant, _, _ = erp.access(request)
        return erp.stock_directory(tenant)

    @router.get("/warehouses/{warehouse_id}/locations")
    def locations(request: Request, warehouse_id: PathID):
        tenant, _, _ = erp.access(request)
        return erp.stock_directory(tenant, warehouse_id)

    @router.get("/stock")
    def stock(
        request: Request,
        warehouse_id: Annotated[int, Query(ge=1, le=2**63 - 1)] | None = None,
        location_id: Annotated[int, Query(ge=1, le=2**63 - 1)] | None = None,
        keyword: Annotated[str, Query(max_length=200)] = "",
        page: Page = 1,
        per_page: PageSize = 20,
    ):
        tenant, _, can_count = erp.access(request, count=True)
        return {
            **erp.inventory_page(
                tenant,
                movements=False,
                page=page,
                per_page=per_page,
                warehouse_id=warehouse_id,
                location_id=location_id,
                keyword=keyword,
            ),
            "can_count": can_count,
        }

    @router.post("/stock/{ledger_id}/count-preview")
    def preview(request: Request, ledger_id: PathID, body: CountPreview):
        tenant, actor, _ = erp.access(request, edit=True, count=True)
        return erp.count_preview(tenant, actor, ledger_id, body.actual_quantity)

    @router.post("/stock/{ledger_id}/count")
    def confirm(request: Request, ledger_id: PathID, body: CountConfirmation):
        tenant, actor, _ = erp.access(request, edit=True, count=True)
        receipt, status = erp.count_confirm(
            request,
            tenant,
            actor,
            ledger_id,
            body.actual_quantity,
            body.baseline_version,
            body.request_id,
        )
        return JSONResponse(receipt, status_code=status)

    app.include_router(router)


def verify_delivery(request):
    tenant, _, _ = erp.access(request)
    sources = erp.inventory_page(tenant, movements=True, page=1, per_page=1)
    with _database(tenant) as db:
        tasks = _service().list_page(db, None, 1, 1)
    observations = {
        "erp_movements_readable": isinstance(sources["data"], list),
        "warehouse_work_orders_readable": isinstance(tasks["data"], list),
    }
    return {"passed": all(observations.values()), "observations": observations}
