"""Authenticated manual audit on the existing Mod route."""

from fastapi import APIRouter, Request

from app.mod_sdk.data_key_audit import audit_request


def register_fastapi_routes(app, mod_id):
    router = APIRouter(prefix=f"/api/mod/{mod_id}")

    @router.post("/audit")
    def audit(request: Request, payload: dict):
        return {"success": True, "data": audit_request(request, payload)}

    app.include_router(router)


def mod_init():
    pass
