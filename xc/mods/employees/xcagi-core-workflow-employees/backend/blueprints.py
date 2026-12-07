"""Authenticated HTTP routes for members of the installed core workflow Mod."""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
from functools import partial
from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request

from app.mod_sdk.errors import BOUNDARY_ERRORS, RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)

MOD_ID = "xcagi-core-workflow-employees"

# Historical URLs this Mod owns. A member also needs a current manifest entry and script.
_COMPATIBLE_IDS = ("label_print", "shipment_mgmt", "receipt_confirm", "wechat_msg")


def _installed_member(mod_id: str, employee_id: str) -> dict[str, Any]:
    from app.mod_sdk.mods_bus import resolve_mod_directory, workflow_employee_entry

    if employee_id not in _COMPATIBLE_IDS:
        raise HTTPException(status_code=404)
    root = Path(__file__).resolve().parents[1]
    installed = resolve_mod_directory(mod_id)
    if mod_id != MOD_ID or not installed or Path(installed).resolve() != root:
        return {}
    return workflow_employee_entry(root, employee_id)


def _unified_err(msg: str, **meta: Any) -> Dict[str, Any]:
    return {
        "success": False,
        "data": {
            "ok": False,
            "summary": msg[:400],
            "items": [],
            "warnings": [],
            "error": msg[:1000],
            "meta": meta,
        },
        "error": msg[:500],
    }


def _missing(employee_id: str):
    return _unified_err(
        "employee module not loaded; expected backend/employees/%s.py with async def run",
        employee_id=employee_id,
        stem=employee_id,
    )


def _failed(envelope):
    return {
        "success": False,
        "error": envelope["error"],
        "result": {"outputs": [{"output": envelope["data"]}]},
    }


def _member_context(request: Request, mod_id: str, employee_id: str, tenant_id) -> dict[str, Any]:
    import httpx

    from app.mod_sdk.mod_employee_llm import mod_employee_complete

    remote = os.environ.get("XCAGI_HOST_BASE_URL")
    base = (remote or "http://127.0.0.1:5000").rstrip("/")

    async def fetch(
        method, url, *, headers=None, timeout=30, json_body=None, data=None, params=None
    ):
        target = url
        client_options = {"timeout": timeout}
        credentials = dict(headers or {})
        if (
            method == "GET"
            and employee_id == "shipment_mgmt"
            and url == base + "/api/shipment/shipment-records/records"
        ):
            # A shipment receipt always observes the authenticated host that admitted the run.
            target = "/api/shipment/shipment-records/records"
            client_options.update(
                transport=httpx.ASGITransport(app=request.app), base_url="http://xcagi-host"
            )
            credentials.update(
                {
                    key: request.headers[key]
                    for key in ("authorization", "cookie", "x-session-id")
                    if key in request.headers
                }
            )
        try:
            async with httpx.AsyncClient(**client_options) as client:
                response = await client.request(
                    method, target, headers=credentials, json=json_body, data=data, params=params
                )
            return {
                "ok": response.status_code < 400,
                "status": response.status_code,
                "text": response.text,
                "error": "",
            }
        except RECOVERABLE_ERRORS:
            logger.debug("workflow employee HTTP request failed", exc_info=True)
            return {"ok": False, "status": 0, "text": "", "error": "request failed"}

    return {
        "mod_id": mod_id,
        "employee_id": employee_id,
        "host_base_url": base,
        "tenant_id": tenant_id,
        "logger": logging.getLogger(f"mod.{mod_id}.emp.{employee_id}"),
        "call_llm": mod_employee_complete,
        "http_get": partial(fetch, "GET"),
        "http_post": partial(fetch, "POST"),
    }


def register_fastapi_routes(app, mod_id: str) -> None:
    from app.mod_sdk.employee_pack_runtime import run_employee_pack_request

    router = APIRouter(prefix=f"/api/mod/{mod_id}", tags=[f"mod-{mod_id}"])

    def installed_employees():
        return [
            {"id": eid, "label": entry.get("label") or eid}
            for eid in _COMPATIBLE_IDS
            if (entry := _installed_member(mod_id, eid))
        ]

    @router.get("/employees/{employee_id}/status")
    def emp_status(request: Request, employee_id: str):
        member = _installed_member(mod_id, employee_id)
        if not member:
            return _missing(employee_id)
        if isinstance(member.get("status"), dict):
            return {"success": True, "data": member["status"]}
        # Older installations can compute live status inside their original run().
        return emp_run(request, employee_id, {"action": "status"})

    @router.post("/employees/{employee_id}/run")
    def emp_run(request: Request, employee_id: str, payload: Dict[str, Any] | None = None):
        if not _installed_member(mod_id, employee_id):
            return _missing(employee_id)

        def execute(work):
            # Re-read the registered installation immediately before the original call.
            from app.mod_sdk.mods_bus import import_mod_backend_py

            if not _installed_member(mod_id, employee_id):
                return _failed(_missing(employee_id))
            root = Path(__file__).resolve().parents[1]
            try:
                current = import_mod_backend_py(str(root), mod_id, f"employees/{employee_id}")
                if not callable(getattr(current, "run", None)):
                    return _failed(_missing(employee_id))
                output = current.run(
                    work.payload, _member_context(request, mod_id, employee_id, work.tenant_id)
                )
                if inspect.isawaitable(output):
                    output = asyncio.run(output)
            except BOUNDARY_ERRORS:
                logger.error("workflow employee run failed")
                return _failed(_unified_err("employee run failed", employee_id=employee_id))
            return {
                "success": output.get("ok") is True,
                "result": {"member_returned": True, "outputs": [{"output": output}]},
            }

        return run_employee_pack_request(
            request, employee_id, employee_id, payload or {}, member=(mod_id, execute)
        )

    @router.get("/status")
    def mod_status():
        return {
            "success": True,
            "data": {
                "mod_id": mod_id,
                "role": "core_workflow_house",
                "employees": [{**e, "stem": e["id"]} for e in installed_employees()],
            },
        }

    @router.get("/employees")
    def list_employees():
        return {
            "success": True,
            "data": [
                {**e, "api_base_path": f"employees/{e['id']}"} for e in installed_employees()
            ],
        }

    app.include_router(router)
    logger.info("core workflow employee routes registered")


def mod_init():
    logger.info("xcagi-core-workflow-employees mod_init")
