"""Catalog shape, visibility and request text normalization."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.infrastructure.mods.artifact_constants import ARTIFACT_EMPLOYEE_PACK
from app.mod_sdk.aux_employee_store import (
    STORE_COLLECTION_WORKFLOW_EMPLOYEE,
    is_aux_employee_pack_mod_id,
)


def is_extension_row(d: dict[str, Any]) -> bool:
    mid = str(d.get("id") or "").strip()
    kind = str(d.get("type") or "mod").strip().lower()
    return mid.lower() not in ("", "all") and kind not in ("category", "template", "shell_seed")


def filter_rows(
    rows: list[dict[str, Any]],
    q: str | None = None,
    author: str | None = None,
    installed: bool | None = None,
) -> list[dict[str, Any]]:
    out = rows
    if q and str(q).strip():
        k = str(q).strip().lower()
        out = [
            r
            for r in out
            if k in (r.get("name") or "").lower()
            or k in (r.get("id") or "").lower()
            or k in (r.get("description") or "").lower()
        ]
    if author and str(author).strip():
        a = str(author).strip().lower()
        out = [r for r in out if a in (r.get("author") or "").lower()]
    if installed is True:
        out = [r for r in out if r.get("is_installed")]
    elif installed is False:
        out = [r for r in out if not r.get("is_installed")]
    return out


def safe_text(value: Any) -> str:
    return str(value or "").strip()


def split_package_file(package_file: str) -> tuple[str, str]:
    raw = safe_text(package_file)
    if ":" in raw:
        mid, version = raw.split(":", 1)
        return (mid.strip(), version.strip())
    return (raw, "")


def item_to_mod_info(
    d: dict[str, Any],
    *,
    base_url: Callable[[], str],
    is_extension: Callable[[dict[str, Any]], bool] = is_extension_row,
) -> dict[str, Any]:
    mid = str(d.get("id") or "").strip()
    name = str(d.get("name") or mid or "未命名").strip() or mid
    ver = str(d.get("version") or "1.0.0").strip() or "1.0.0"
    author = str(d.get("author") or "—").strip() or "—"
    desc = str(d.get("description") or "").strip()
    installed = is_extension(d)
    row = {
        "id": mid,
        "name": name,
        "version": ver,
        "author": author,
        "description": desc,
        "package_file": None,
        "is_installed": installed,
        "download_count": 0,
        "total_downloads": 0,
        "avg_rating": 0.0,
        "rating_count": 0,
        "created_at": None,
        "dependencies": d.get("dependencies") if isinstance(d.get("dependencies"), dict) else {},
        "source": "local",
        "catalog_base_url": base_url(),
    }
    if installed and is_aux_employee_pack_mod_id(mid):
        row["artifact"] = ARTIFACT_EMPLOYEE_PACK
        row["store_collection"] = STORE_COLLECTION_WORKFLOW_EMPLOYEE
    return row


def remote_to_mod_info(
    d: dict[str, Any], installed_ids: set[str], *, base_url: Callable[[], str]
) -> dict[str, Any]:
    mid = str(d.get("id") or d.get("pkg_id") or "").strip()
    version = str(d.get("version") or "1.0.0").strip() or "1.0.0"
    name = str(d.get("name") or mid or "未命名").strip() or mid
    raw_commerce = d.get("commerce")
    commerce: dict[str, Any] = dict(raw_commerce) if isinstance(raw_commerce, dict) else {}
    download_url = str(d.get("download_url") or "").strip()
    from app.enterprise.mod_entitlements import is_mod_visible_for_enterprise
    from app.infrastructure.mods.install_receipts import verified_global_install
    from app.mod_sdk.host_foundation import catalog_store_collection

    row_out = {
        "id": mid,
        "pkg_id": mid,
        "name": name,
        "version": version,
        "author": str(
            (d or {}).get("author") or d.get("publisher") or commerce.get("seller") or "—"
        ).strip()
        or "—",
        "description": str(d.get("description") or "").strip(),
        "package_file": f"{mid}:{version}",
        "download_url": download_url,
        "is_installed": mid in installed_ids
        or (
            d.get("public_listing") is True
            and is_mod_visible_for_enterprise(mid)
            and verified_global_install(mid)
        ),
        "download_count": int(d.get("download_count") or d.get("total_downloads") or 0),
        "total_downloads": int(d.get("total_downloads") or d.get("download_count") or 0),
        "avg_rating": float(d.get("avg_rating") or 0.0),
        "rating_count": int(d.get("rating_count") or 0),
        "created_at": d.get("created_at") or d.get("updated_at"),
        "dependencies": d.get("dependencies") if isinstance(d.get("dependencies"), dict) else {},
        "artifact": d.get("artifact") or "mod",
        "mod_category": str(d.get("mod_category") or "").strip(),
        "mod_category_label": str(d.get("mod_category_label") or "").strip(),
        "sha256": d.get("sha256"),
        "commerce": commerce,
        "license": d.get("license"),
        "source": "remote",
        "catalog_base_url": base_url(),
        "store_collection": str(
            (d or {}).get("store_collection") or commerce.get("collection") or ""
        ).strip(),
        "public_listing": bool(d.get("public_listing")),
    }
    from app.mod_sdk.host_foundation import (
        STORE_COLLECTION_HOST_FOUNDATION,
        is_host_foundation_employee_pack,
    )

    if is_host_foundation_employee_pack(mid):
        row_out["store_collection"] = STORE_COLLECTION_HOST_FOUNDATION
    elif not row_out["store_collection"]:
        row_out["store_collection"] = catalog_store_collection(row_out)
    return row_out


def inject_host_foundation_row(available: list[dict[str, Any]], installed_ids: set[str]) -> None:
    from app.mod_sdk.host_foundation import (
        HOST_FOUNDATION_EMPLOYEE_PACK_ID,
        STORE_COLLECTION_HOST_FOUNDATION,
        host_foundation_catalog_row,
        is_host_foundation_pack_installed,
        is_infrastructure_mod_hidden_from_store,
    )

    installed = (
        HOST_FOUNDATION_EMPLOYEE_PACK_ID in installed_ids or is_host_foundation_pack_installed()
    )
    for row in available:
        if (
            not isinstance(row, dict)
            or str(row.get("id") or "") != HOST_FOUNDATION_EMPLOYEE_PACK_ID
        ):
            continue
        # 远端目录可能把宿主基础能力误归到 workflow_employee 且安装态来自远端；
        # 用本机权威分区与安装态归一化，避免「宿主基础员工」标签为空。
        row["store_collection"] = STORE_COLLECTION_HOST_FOUNDATION
        row["artifact"] = "employee_pack"
        row["is_installed"] = installed
        return
    available.insert(0, host_foundation_catalog_row(installed=installed))
    i = 0
    while i < len(available):
        mid = str(available[i].get("id") or "").strip()
        row = available[i]
        listed = bool(row.get("public_listing")) if isinstance(row, dict) else False
        if (
            mid != HOST_FOUNDATION_EMPLOYEE_PACK_ID
            and is_infrastructure_mod_hidden_from_store(mid)
            and (not listed)
        ):
            available.pop(i)
            continue
        i += 1
