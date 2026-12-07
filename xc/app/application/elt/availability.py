"""Deployment and edition eligibility for the ELT center."""

from __future__ import annotations

from collections.abc import Callable

from app.application.elt.errors import EltError
from app.utils.deployment import env_flag


def elt_unavailability(resolve_sku: Callable[[], str | None] | None = None) -> EltError | None:
    if not env_flag("FHD_ELT_CENTER_ENABLED"):
        return EltError("ELT_CENTER_DISABLED", "数据对接中心尚未启用", status_code=403)
    if resolve_sku is None:
        from app.mod_sdk.product_skus import resolve_product_sku

        resolve_sku = resolve_product_sku
    if resolve_sku() != "enterprise":
        return EltError("ELT_ENTERPRISE_REQUIRED", "数据对接中心仅在企业版中提供", status_code=403)
    return None
