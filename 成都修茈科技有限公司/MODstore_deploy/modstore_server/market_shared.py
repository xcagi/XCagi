"""XC AGI 在线市场共享常量、辅助函数与依赖别名。"""

from __future__ import annotations

import json
import os
import re
import time
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any, Dict, Optional

from fastapi import Header, HTTPException, Request
from sqlalchemy.orm import Session

from modstore_server.api.deps import get_current_user, require_admin
from modstore_server.catalog_publication_policy import (
    MOD_CATEGORY_LABELS,
    derive_mod_category,
    is_market_product_artifact,
)
from modstore_server.duty_roster import (
    employee_partition_meta,
    is_restricted_market_package,
)
from modstore_server.models import CatalogItem, Entitlement, User

_get_current_user = get_current_user
_require_admin = require_admin


def market_item_public(item: Any) -> bool:
    return (
        bool(item.is_public)
        and is_market_product_artifact(item.artifact)
        and item.compliance_status == "approved"
        and not is_restricted_market_package(item.pkg_id, item.artifact)
    )


def purchase_is_current(session: Session, user_id: int, catalog_id: int) -> bool:
    """An inactive entitlement proves a gateway purchase was refunded/revoked.

    Legacy wallet purchases predate entitlements and remain valid when no entitlement row exists.
    """
    rows = (
        session.query(Entitlement)
        .filter(
            Entitlement.user_id == int(user_id),
            Entitlement.catalog_id == int(catalog_id),
        )
        .all()
    )
    return not rows or any(bool(row.is_active) for row in rows)


def market_item_visible_to_user(item: Any, user: User | None, *, purchased: bool = False) -> bool:
    return not is_restricted_market_package(item.pkg_id, item.artifact) and (
        market_item_public(item)
        or bool(user and (user.is_admin or item.author_id == user.id or purchased))
    )


MATERIAL_CATEGORY_LABELS = {
    "ai_employee": "员工",
    "mod_asset": "模块",
}


LICENSE_SCOPE_LABELS = {
    "personal": "个人使用",
    "commercial": "商业授权",
    "free_personal": "免费个人用",
    "enterprise": "企业级",
}

_CONTACT_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
_CONTACT_SUBMIT_TIMES: dict[str, list[float]] = defaultdict(list)
_CONTACT_SUBMIT_LIMIT = int(os.environ.get("MODSTORE_PUBLIC_CONTACT_LIMIT", "10"))
_CONTACT_SUBMIT_WINDOW_SEC = int(os.environ.get("MODSTORE_PUBLIC_CONTACT_WINDOW_SEC", "3600"))

# 公司名联网匹配：只读、可略频繁，与表单提交分开计数
_CONTACT_MATCH_TIMES: dict[str, list[float]] = defaultdict(list)
_CONTACT_MATCH_LIMIT = int(os.environ.get("MODSTORE_PUBLIC_CONTACT_MATCH_LIMIT", "40"))
_CONTACT_MATCH_WINDOW_SEC = int(os.environ.get("MODSTORE_PUBLIC_CONTACT_MATCH_WINDOW_SEC", "600"))

_WORKBENCH_MATCH_TIMES: dict[str, list[float]] = defaultdict(list)
_WORKBENCH_MATCH_LIMIT = int(os.environ.get("MODSTORE_WORKBENCH_COMPANY_MATCH_LIMIT", "80"))
_WORKBENCH_MATCH_WINDOW_SEC = int(
    os.environ.get("MODSTORE_WORKBENCH_COMPANY_MATCH_WINDOW_SEC", "600")
)


def _optional_current_user(
    authorization: Optional[str] = Header(None),
) -> Optional[User]:
    if not authorization:
        return None
    try:
        return _get_current_user(authorization)
    except HTTPException as exc:
        if exc.status_code != 401:
            raise
        return None


def market_product_type(
    artifact: str | None,
    pkg_id: str | None = None,
    material_category: str | None = None,
) -> str | None:
    """Commercial type, independent of historical artifact/metadata storage format."""
    if not is_market_product_artifact(artifact):
        return None
    art = str(artifact or "").strip().lower()
    pid = str(pkg_id or "").strip().lower()
    from modstore_server.catalog_quality import PUBLIC_OFFICE_EMPLOYEE_PKG_IDS

    if (
        art == "employee_pack"
        or str(material_category or "").strip().lower() == "ai_employee"
        or pid in PUBLIC_OFFICE_EMPLOYEE_PKG_IDS
        or pid in {"lan-gate-ai-employee", "xcagi-host-foundation-employee"}
        or pid.startswith("xcagi-workflow-employee-")
        or re.search(r"-(?:generate|full-read)-employee$", pid)
        or (
            pid.startswith(("csv-", "excel-", "pdf-", "ppt-", "word-"))
            and pid.endswith("-employee")
        )
    ):
        return "employee"
    return "module"


def _normalize_material_category(
    raw: str | None,
    artifact: str | None = None,
    pkg_id: str | None = None,
) -> str:
    kind = market_product_type(artifact, pkg_id, raw)
    if kind == "employee":
        return "ai_employee"
    if kind == "module":
        return "mod_asset"
    # Preserve original legacy metadata for historical receipts; never a public facet.
    return (raw or "").strip() or "legacy"


def _normalize_license_scope(raw: str | None, price: float = 0.0) -> str:
    value = (raw or "").strip()
    if value in LICENSE_SCOPE_LABELS:
        return value
    return "commercial" if float(price or 0) > 0 else "personal"


def _normalize_origin_type(raw: str | None) -> str:
    value = (raw or "").strip()
    return value or "original"


def _normalize_ip_risk_level(raw: str | None) -> str:
    value = (raw or "").strip().lower()
    return value if value in {"low", "medium", "high"} else "low"


def _effective_license_scope(item: CatalogItem) -> str:
    return _normalize_license_scope(getattr(item, "license_scope", None), float(item.price or 0))


def _entitlement_metadata(item: CatalogItem, source: str) -> str:
    return json.dumps(
        {
            "source": source,
            "license_scope": _effective_license_scope(item),
            "material_category": _normalize_material_category(
                getattr(item, "material_category", None),
                getattr(item, "artifact", None),
                getattr(item, "pkg_id", None),
            ),
            "origin_type": _normalize_origin_type(getattr(item, "origin_type", None)),
            "ip_risk_level": _normalize_ip_risk_level(getattr(item, "ip_risk_level", None)),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _catalog_item_payload(
    item: CatalogItem,
    *,
    purchased: bool = False,
    favorited: bool = False,
    favorite_count: int = 0,
    user_has_review: bool = False,
    complaint_count: int = 0,
    include_partition: bool = True,
) -> Dict[str, Any]:
    material_category = _normalize_material_category(
        getattr(item, "material_category", None),
        getattr(item, "artifact", None),
        getattr(item, "pkg_id", None),
    )
    license_scope = _effective_license_scope(item)
    employee_partition = (
        employee_partition_meta(
            getattr(item, "pkg_id", None),
            getattr(item, "artifact", None),
        )
        if include_partition
        else {}
    )
    mod_category = (
        derive_mod_category(
            getattr(item, "pkg_id", None),
            explicit=getattr(item, "mod_category", None),
            artifact=getattr(item, "artifact", None) or "mod",
        )
        if material_category == "mod_asset"
        else ""
    )
    payload = {
        "id": item.id,
        "pkg_id": item.pkg_id,
        "version": item.version,
        "name": item.name,
        "description": item.description,
        "price": float(item.price or 0),
        "artifact": item.artifact,
        "product_type": market_product_type(item.artifact, item.pkg_id, item.material_category),
        "material_category": material_category,
        "material_category_label": MATERIAL_CATEGORY_LABELS.get(
            material_category, material_category
        ),
        "license_scope": license_scope,
        "license_scope_label": LICENSE_SCOPE_LABELS.get(license_scope, license_scope),
        "origin_type": _normalize_origin_type(getattr(item, "origin_type", None)),
        "ip_risk_level": _normalize_ip_risk_level(getattr(item, "ip_risk_level", None)),
        "compliance_status": getattr(item, "compliance_status", None) or "approved",
        "rank_score": float(getattr(item, "rank_score", 100.0) or 0),
        "delist_reason": getattr(item, "delist_reason", None) or "",
        "industry": getattr(item, "industry", None) or "通用",
        "security_level": getattr(item, "security_level", None) or "personal",
        "author_id": item.author_id,
        "purchased": purchased,
        "favorited": favorited,
        "favorite_count": max(0, int(favorite_count or 0)),
        "user_has_review": user_has_review,
        "complaint_count": complaint_count,
        "created_at": item.created_at.isoformat() if item.created_at else "",
        "mod_category": mod_category,
        "mod_category_label": MOD_CATEGORY_LABELS.get(mod_category, ""),
    }
    payload.update(employee_partition)
    return payload


def _grant_catalog_entitlement(
    session,
    *,
    user_id: int,
    item: CatalogItem,
    source: str,
    source_order_id: str = "",
) -> None:
    ent_type = "employee" if (item.artifact or "") == "employee_pack" else "mod"
    existing = (
        session.query(Entitlement)
        .filter(
            Entitlement.user_id == user_id,
            Entitlement.catalog_id == item.id,
            Entitlement.is_active.is_(True),
        )
        .first()
    )
    if existing:
        existing.metadata_json = _entitlement_metadata(item, source)
        if source_order_id:
            existing.source_order_id = source_order_id
        return
    session.add(
        Entitlement(
            user_id=user_id,
            catalog_id=item.id,
            entitlement_type=ent_type,
            source_order_id=source_order_id,
            metadata_json=_entitlement_metadata(item, source),
            granted_at=datetime.now(UTC),
            is_active=True,
        )
    )


def _public_contact_client_key(request: Request) -> str:
    xff = (request.headers.get("x-forwarded-for") or "").strip()
    if xff:
        return xff.split(",")[0].strip()[:128] or "unknown"
    if request.client and request.client.host:
        return request.client.host[:128]
    return "unknown"


def _public_contact_rate_allow(key: str) -> None:
    now = time.time()
    cutoff = now - _CONTACT_SUBMIT_WINDOW_SEC
    bucket = _CONTACT_SUBMIT_TIMES[key]
    bucket[:] = [t for t in bucket if t > cutoff]
    if len(bucket) >= _CONTACT_SUBMIT_LIMIT:
        raise HTTPException(status_code=429, detail="提交过于频繁，请稍后再试")
    bucket.append(now)


def _public_contact_company_match_rate_allow(key: str) -> None:
    """联系页公司匹配专用限流（不与表单提交共用配额）。"""
    now = time.time()
    cutoff = now - _CONTACT_MATCH_WINDOW_SEC
    bucket = _CONTACT_MATCH_TIMES[key]
    bucket[:] = [t for t in bucket if t > cutoff]
    if len(bucket) >= _CONTACT_MATCH_LIMIT:
        raise HTTPException(status_code=429, detail="匹配请求过于频繁，请稍后再试")
    bucket.append(now)


def _workbench_company_match_rate_allow(key: str) -> None:
    """工作台联网公司匹配：已登录用户单独计数，配额略高于公开联系页。"""
    now = time.time()
    cutoff = now - _WORKBENCH_MATCH_WINDOW_SEC
    bucket = _WORKBENCH_MATCH_TIMES[key]
    bucket[:] = [t for t in bucket if t > cutoff]
    if len(bucket) >= _WORKBENCH_MATCH_LIMIT:
        raise HTTPException(status_code=429, detail="联网搜索过于频繁，请稍后再试")
    bucket.append(now)
