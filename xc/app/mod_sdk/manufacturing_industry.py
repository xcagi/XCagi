"""SDK assembly for the manufacturing industry Mods (18–23).

The ERP continues to own inventory/BOM/order facts. No Mod route here posts a
movement, releases a batch, signs a document or creates a parallel task runtime.
"""

from __future__ import annotations

from datetime import date
from inspect import signature
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query

from app.application.manufacturing_batch_evidence import (
    read_batch_evidence,
    read_expiry_candidates,
)
from app.domain.app_pure.manufacturing_industry_rules import (
    furniture_material_estimate,
    lot_evidence_gaps,
    print_production_estimate,
    scale_material_plan,
    textile_variant_plan,
)
from app.infrastructure.auth.dependencies import require_permission

_INDUSTRIES = {
    "chemical-materials-industry": "chemical",
    "food-beverage-industry": "food",
    "textile-apparel-industry": "textile",
    "pharma-medical-industry": "medical",
    "packaging-printing-industry": "printing",
    "home-furniture-industry": "furniture",
}
_require_business_read = require_permission("shipment.view")


def _tenant(user: Any) -> int:
    tenant_id = getattr(user, "tenant_id", None)
    if type(tenant_id) is not int or tenant_id <= 0:
        raise HTTPException(403, detail="企业归属缺失")
    return tenant_id


def _plan(operation, body: dict[str, Any], **fixed) -> dict[str, Any]:
    if set(body) & set(fixed):
        raise HTTPException(422, detail="禁止覆盖行业或企业身份")
    try:
        args = signature(operation).bind(**body, **fixed)
    except TypeError as exc:
        raise HTTPException(422, detail="业务参数缺失或包含未知字段") from exc
    try:
        result = operation(*args.args, **args.kwargs)
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc
    return {"success": True, "data": result, "committed": False}


def register_industry_manufacturing_routes(app: FastAPI, mod_id: str) -> None:
    """Expose only the actual operations implemented for the installed Mod."""
    industry = _INDUSTRIES.get(mod_id)
    if industry is None:
        raise ValueError("unknown manufacturing industry Mod")
    router = APIRouter(prefix=f"/api/mod/{mod_id}", tags=[mod_id])

    if industry in {"chemical", "food", "medical"}:
        @router.get("/batch-evidence")
        def batch_evidence(
            product_id: int = Query(gt=0),
            batch_no: str = Query(min_length=1, max_length=50),
            user: Any = Depends(_require_business_read),
        ):
            return _plan(read_batch_evidence, {"product_id": product_id, "batch_no": batch_no},
                         tenant_id=_tenant(user))

        @router.post("/evidence-gaps")
        def evidence_gaps(body: dict[str, Any], user: Any = Depends(_require_business_read)):
            _tenant(user)
            result = _plan(lot_evidence_gaps, body, industry=industry)
            return {"success": True, "data": {
                "missing_fields": result["data"],
                "references_verified": False,
                "release_authorized": False,
            }, "committed": False}

    if industry in {"chemical", "food", "textile"}:
        @router.post("/material-plan")
        def material_plan(body: dict[str, Any], user: Any = Depends(_require_business_read)):
            _tenant(user)
            return _plan(scale_material_plan, body)

    if industry in {"food", "medical"}:
        @router.post("/expiry-candidates")
        def expiry_candidates(body: dict[str, Any], user: Any = Depends(_require_business_read)):
            try:
                planned_date = date.fromisoformat(body.get("as_of", ""))
            except (TypeError, ValueError) as exc:
                raise HTTPException(422, detail="需要 ISO 日期") from exc
            if planned_date < date.today():
                raise HTTPException(422, detail="当前库存不能用于历史时点的可用量推断")
            return _plan(read_expiry_candidates, body, tenant_id=_tenant(user))

    if industry == "textile":
        @router.post("/variant-plan")
        def variant_plan(body: dict[str, Any], user: Any = Depends(_require_business_read)):
            _tenant(user)
            return _plan(textile_variant_plan, body)

    if industry == "printing":
        @router.post("/production-estimate")
        def production_estimate(body: dict[str, Any], user: Any = Depends(_require_business_read)):
            _tenant(user)
            return _plan(print_production_estimate, body)

    if industry == "furniture":
        @router.post("/material-estimate")
        def material_estimate(body: dict[str, Any], user: Any = Depends(_require_business_read)):
            _tenant(user)
            return _plan(furniture_material_estimate, body)

    app.include_router(router)
