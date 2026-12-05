"""HTTP routes for the deterministic top-architect employee pack."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Request

logger = logging.getLogger(__name__)

EMPLOYEE_ID = "top-architect"
EMPLOYEE_STEM = "top_architect"
EMPLOYEE_LABEL = "顶级架构师员工"


def register_fastapi_routes(app: Any, mod_id: str) -> None:
    """Register discovery, execution, and health routes for the employee."""
    router = APIRouter(prefix=f"/api/mod/{mod_id}", tags=[f"emp-pack-{mod_id}"])

    @router.get("/employees")
    async def list_employees() -> dict[str, Any]:
        """List the deterministic architecture reviewer exposed by this pack."""
        return {
            "success": True,
            "data": [
                {
                    "id": EMPLOYEE_ID,
                    "label": EMPLOYEE_LABEL,
                    "summary": "确定性、只读的架构依赖边界审查",
                }
            ],
        }

    @router.post(f"/employees/{EMPLOYEE_ID}/run")
    def employee_run(request: Request, payload: dict[str, Any] | None = None):
        """Run a read-only architecture dependency review."""
        from app.mod_sdk.employee_pack_runtime import run_employee_pack_request

        return run_employee_pack_request(request, EMPLOYEE_ID, EMPLOYEE_STEM, payload or {})

    @router.get(f"/employees/{EMPLOYEE_ID}/status")
    async def employee_status() -> dict[str, Any]:
        """Report whether the stateless reviewer is ready."""
        return {
            "success": True,
            "data": {"employee_id": EMPLOYEE_ID, "status": "ready", "read_only": True},
        }

    app.include_router(router)
    logger.info("top-architect routes registered mod_id=%s", mod_id)


def mod_init() -> None:
    """Initialize the stateless employee pack."""
    logger.info("top-architect employee pack initialized")
