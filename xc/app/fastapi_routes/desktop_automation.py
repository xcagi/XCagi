"""Application profiles and authenticated Agent workflows for the desktop host."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.application.computer_use import ComputerUseService
from app.desktop_automation.profiles import ProfileStoreUnavailable
from app.fastapi_routes.tools_execute import run_tools_execute_agent
from app.infrastructure.auth.dependencies import get_logged_in_user, require_admin_user

router = APIRouter(
    prefix="/api/desktop/automation",
    tags=["desktop-automation"],
    dependencies=[Depends(get_logged_in_user)],
)


class RunWorkflowBody(BaseModel):
    app_id: str = Field(..., min_length=1, max_length=64)
    workflow: Literal["open_app", "app_status"]
    params: dict[str, Any] = Field(default_factory=dict)
    driver: Literal["", "mac"] = ""


class RegisterProfileBody(BaseModel):
    profile: dict[str, Any]


_PROFILE_RESPONSES = {503: {"description": "Application profile store unavailable"}}


def _profiles_unavailable():
    return JSONResponse(
        status_code=503,
        content={
            "success": False,
            "error_code": "desktop_profiles_unavailable",
            "message": "无法读取或保存桌面应用档案",
        },
    )


@router.get("/status", responses=_PROFILE_RESPONSES)
def automation_status():
    service = ComputerUseService()
    try:
        count = len(service.list_profiles())
    except ProfileStoreUnavailable:
        return _profiles_unavailable()
    return {
        "success": True,
        "data": {
            "scope": "application_profiles",
            "profiles": count,
            "drivers": {
                "windows": False,
                "mac": service.profile_driver_available(),
                "mcp_wechat": False,
            },
        },
    }


@router.get("/profiles", responses=_PROFILE_RESPONSES)
def list_profiles():
    try:
        profiles = ComputerUseService().list_profiles()
    except ProfileStoreUnavailable:
        return _profiles_unavailable()
    return {"success": True, "data": {"profiles": profiles}}


@router.get("/profiles/{app_id}", responses=_PROFILE_RESPONSES)
def get_profile(app_id: str):
    try:
        profile = ComputerUseService().get_profile(app_id)
    except ProfileStoreUnavailable:
        return _profiles_unavailable()
    if not profile:
        raise HTTPException(status_code=404, detail="profile not found")
    return {"success": True, "data": profile}


@router.post("/profiles", dependencies=[Depends(require_admin_user)], responses=_PROFILE_RESPONSES)
def register_profile(body: RegisterProfileBody):
    result = ComputerUseService().register_profile(body.profile)
    if result.get("error_code") == "desktop_profiles_unavailable":
        return _profiles_unavailable()
    return {"success": result.get("success", False), "data": result}


@router.post("/workflow/run", responses={202: {"description": "Awaiting approval or completion"}})
def run_workflow(body: RunWorkflowBody, request: Request, response: Response):
    """Open a registered app or read its status. For open_app, send an Idempotency-Key header."""
    receipt, status = run_tools_execute_agent(
        request=request,
        body={
            "tool_id": "desktop_automation",
            "action": body.workflow,
            "params": {"app_id": body.app_id},
        },
        route_path="/api/desktop/automation/workflow/run",
    )
    response.status_code = status
    data = receipt.get("result", {"success": False, "error": receipt.get("message")})
    return {**receipt, "data": data}
