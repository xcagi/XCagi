"""Protect globally stored shipment ETL from tenant accounts."""

from fastapi import HTTPException, Request

from app.mod_sdk.product_skus import resolve_product_sku
from app.utils.deployment import deployment_is_production, deployment_is_staging, env_flag
from app.utils.excel.elt_env import reject_legacy_elt_env


def _shipment_elt_must_check() -> bool:
    reject_legacy_elt_env()
    enterprise = resolve_product_sku() == "enterprise"
    return bool(
        enterprise
        or deployment_is_production()
        or deployment_is_staging()
        or env_flag("FHD_SHIPMENT_ELT_REQUIRE_RBAC")
    )


def require_tenant_elt_preview(request: Request) -> None:
    """上传件的 OCR 预览按当前租户放行；入库写库仍走旧门禁。"""
    if not _shipment_elt_must_check():
        return
    from app.application.facades.session_facade import get_auth_service
    from app.infrastructure.auth.dependencies import get_logged_in_user

    user = get_logged_in_user(request)
    if getattr(user, "tenant_id", None) is None:
        raise HTTPException(403, "旧送货单 ETL 未提供租户数据隔离")
    auth = get_auth_service()
    if not (
        auth.has_permission(user, "elt.execute") or auth.has_permission(user, "shipment.create")
    ):
        raise HTTPException(403, "权限不足")


def require_legacy_shipment_elt_access(request: Request) -> None:
    enterprise = resolve_product_sku() == "enterprise"
    if not _shipment_elt_must_check():
        return
    from app.application.facades.session_facade import get_auth_service
    from app.infrastructure.auth.dependencies import get_logged_in_user

    user = get_logged_in_user(request)
    if enterprise and not (
        getattr(user, "role", None) == "admin"
        and getattr(user, "tier", None) == "admin"
        and getattr(user, "tenant_id", None) is None
    ):
        raise HTTPException(403, "旧送货单 ETL 未提供租户数据隔离")
    if not get_auth_service().has_permission(user, "shipment.create"):
        raise HTTPException(403, "权限不足")
