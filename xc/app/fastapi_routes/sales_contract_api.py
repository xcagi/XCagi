"""销售合同 API（模板预览 / LLM 解析）— 注册至 FastAPI 主应用。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.infrastructure.auth.dependencies import get_logged_in_user

router = APIRouter(prefix="/api/sales-contract", tags=["sales-contract"])


class ResolveFromTextBody(BaseModel):
    text: str = Field(..., min_length=1)


_CONTRACT_TYPE = "sales_contract_docx"


def _tenant(user: Any) -> int:
    tenant = getattr(user, "tenant_id", None)
    if type(tenant) is not int or tenant <= 0:
        raise HTTPException(403, "缺少企业模板原件归属")
    return tenant


def _template_options(tenant: int) -> list[dict[str, Any]]:
    from app.application.template_app_service import get_template_app_service
    from app.application.template_mutation_receipt import owned_template_location
    from app.infrastructure.tenant_scope import owned_tenant_scope

    service = get_template_app_service()
    with owned_tenant_scope(tenant):
        rows = service.list_by_type(_CONTRACT_TYPE, active_only=True)
        default = service.get_default_for_type(_CONTRACT_TYPE)
    options = []
    for row in rows:
        if row.get("tenant_id") != tenant or not row.get("exists"):
            continue
        try:
            _, path = owned_template_location(row["file_path"], str(tenant))
        except (ValueError, OSError):
            continue
        if path.suffix.lower() != ".docx" or not path.is_file():
            continue
        key = row["id"]
        options.append(
            {
                "id": key,
                "slug": key,
                "label": row["name"],
                "display_name": row["name"],
                "role": _CONTRACT_TYPE,
                "is_active": True,
                "is_default": bool(default and default["id"] == key),
            }
        )
    return options


@router.get("/templates")
def list_templates(user: Any = Depends(get_logged_in_user)):
    options = _template_options(_tenant(user))
    return JSONResponse({"success": True, "data": options})


@router.get("/template-preview")
def template_preview(
    slug: str | None = None, template_id: str | None = None, user: Any = Depends(get_logged_in_user)
):
    from app.application.template_mutation_receipt import read_owned_template_original
    from app.db.session import get_db
    from app.infrastructure.documents.price_list_export import (
        build_sales_contract_template_preview_json,
    )

    tenant = _tenant(user)
    if slug and template_id and slug != template_id:
        raise HTTPException(422, "模板编号不一致")
    selected = template_id or slug or ""
    if not selected or selected == "sales_contract_default":
        selected = next(
            (item["id"] for item in _template_options(tenant) if item["is_default"]), ""
        )
        if not selected:
            raise HTTPException(409, "默认销售合同尚未绑定可读取的企业原件")
    key = selected.removeprefix("db:")
    if not key.isascii() or not key.isdecimal() or len(key) > 19 or not 0 < int(key) < 2**63:
        raise HTTPException(404, "模板不存在")
    try:
        with get_db() as db:
            suffix, content = read_owned_template_original(
                db, int(key), tenant, template_type=_CONTRACT_TYPE
            )
        if suffix != ".docx":
            raise ValueError("请选择 Word 合同原件")
        preview = build_sales_contract_template_preview_json(f"db:{int(key)}", original=content)
    except FileNotFoundError:
        raise HTTPException(404, "模板原件不存在") from None
    except (OSError, ValueError, KeyError):
        raise HTTPException(422, "合同原件无法核验，请检查文件和表头") from None
    return JSONResponse({"success": True, "data": preview})


@router.post("/resolve-from-text")
def resolve_from_text(body: ResolveFromTextBody):
    text = body.text.strip()
    # 轻量规则抽取；完整 LLM 路径可在后续接入
    products: list[dict[str, Any]] = []
    if "产品" in text or "SKU" in text:
        products.append({"name": "定制软件服务", "quantity": 1, "unit_price": 0})
    return JSONResponse(
        {
            "success": True,
            "data": {
                "party_a": "",
                "party_b": "",
                "total_amount_number": "",
                "products": products,
                "raw_text": text[:4000],
            },
        }
    )
