"""HTTP endpoints for assigning an employee to review inventory replenishment."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.fastapi_routes.domains.agent.route_support import authenticated_runtime_context
from app.infrastructure.auth.agent_mod_scope import AgentModAuthorizationError
from app.infrastructure.auth.agent_principal import AgentPrincipal, require_agent_principal

router = APIRouter()


class InventoryReviewDutyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    employee_id: str = Field(min_length=1, max_length=128)
    review_limit: int = Field(ge=0, le=2147483647)
    previous_generation: str | None = Field(default=None, min_length=32, max_length=32)


@router.get("/api/inventory/replenishment-review-duty")
def get_inventory_review_duty(principal: AgentPrincipal = Depends(require_agent_principal)):
    from app.application.employee_runtime.inventory_review import read_inventory_review_duty

    try:
        return {"duty": read_inventory_review_duty(authenticated_runtime_context({}, principal))}
    except (PermissionError, AgentModAuthorizationError) as exc:
        raise HTTPException(403, detail="无权读取该企业的库存审核委任") from exc


@router.put("/api/inventory/replenishment-review-duty")
def put_inventory_review_duty(
    body: InventoryReviewDutyRequest, principal: AgentPrincipal = Depends(require_agent_principal)
):
    from app.application.employee_runtime.inventory_review import set_inventory_review_duty

    try:
        duty = set_inventory_review_duty(
            authenticated_runtime_context({}, principal), **body.model_dump()
        )
    except (PermissionError, AgentModAuthorizationError) as exc:
        raise HTTPException(403, detail="无权变更该企业或员工的库存审核委任") from exc
    except ValueError as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    return {"duty": duty}
