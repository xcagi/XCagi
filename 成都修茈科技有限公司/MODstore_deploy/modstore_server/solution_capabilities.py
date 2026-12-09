"""Read-only planning projection of existing public MOD manifests and market metadata.

This is not an entitlement or install catalogue. Only the existing signed
package verification and account-bound delivery path can create install pins.
"""
from __future__ import annotations

import json
from pathlib import Path

from modstore_server.catalog_publication_policy import is_private_package, require_public_manifest
from modstore_server.catalog_store import load_store
from modstore_server.duty_roster import all_planned_employee_ids, is_restricted_market_package
from modstore_server.host_foundation_pack import HOST_FOUNDATION_EMPLOYEE_PACK_ID, is_infrastructure_pkg
from modstore_server.market_catalog_api import _market_catalog_visibility_filters
from modstore_server.models import CatalogItem
from modstore_server.operational_errors import RECOVERABLE_ERRORS
from modstore_server.solution_advisor_catalog import CatalogLookupUnavailable

_MAX_ROWS = 1024
_MAX_CONTEXT_CHARS = 30000
_LAYERS = ("foundation", "system", "industry", "tools", "_employees")


def _host_source_root() -> Path | None:
    from modman.repo_config import resolved_xcagi
    from modstore_server.infrastructure.library_paths import cfg

    configured = resolved_xcagi(cfg())
    canonical = Path(__file__).resolve().parents[3] / "xc"
    for root in (canonical, configured):
        if root is not None and (root / "mods").is_dir():
            return root
    return None


def _read_manifest(path: Path) -> dict:
    if path.is_symlink() or not path.is_file():
        return {}
    if path.stat().st_size > 512_000:
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def public_system_ids() -> frozenset[str]:
    root = _host_source_root()
    if root is None:
        return frozenset()
    values = _read_manifest(root / "config" / "industry_baseline.json").get("system_mod_ids")
    return frozenset(v for v in values if isinstance(v, str)) if isinstance(values, list) else frozenset()


def _visible(record: dict) -> bool:
    pid = record.get("id")
    artifact = record.get("artifact") or "mod"
    return (
        isinstance(pid, str)
        and bool(pid)
        and artifact in ("mod", "employee_pack")
        and str(record.get("scope") or "").lower() != "account"
        and record.get("mod_category") != "custom"
        and not is_private_package(record)
        and record.get("market_visible") is not False
        and pid != HOST_FOUNDATION_EMPLOYEE_PACK_ID
        and pid.lower() not in all_planned_employee_ids()
        and not is_infrastructure_pkg(pid.lower())
        and not is_restricted_market_package(pid, artifact)
    )


def _source_manifests() -> dict[str, dict]:
    """Use the existing source directories; never scan customer deliveries or mods_admin."""
    root = _host_source_root()
    if root is None:
        return {}
    base = root / "mods"
    if base.is_symlink():
        return {}
    result = {}
    conflicts = set()
    for directory in (base, *(base / layer for layer in _LAYERS)):
        if directory.is_symlink() or not directory.is_dir():
            continue
        for child in sorted(directory.iterdir()):
            if child.is_symlink() or not child.is_dir() or child.name in (*_LAYERS, "custom", "bridge"):
                continue
            manifest = _read_manifest(child / "manifest.json")
            if manifest.get("id") != child.name or not _visible(manifest):
                continue
            try:
                require_public_manifest(manifest)
            except ValueError:
                continue
            if child.name in result and result[child.name] != manifest:
                conflicts.add(child.name)
            result[child.name] = manifest
    return {pid: manifest for pid, manifest in result.items() if pid not in conflicts}


def _summary(record: dict, kind: str | None, source: str) -> dict:
    tags = record.get("tags")
    return {
        "id": record["id"],
        "type": kind or "待分类",
        "name": str(record.get("name") or record["id"])[:80],
        "description": str(record.get("description") or "")[:100],
        "tags": [v[:24] for v in tags if isinstance(v, str)][:5] if isinstance(tags, list) else [],
        "source": source,
    }


def public_capability_context(db, questions: list[str]) -> dict:
    """Expose semantic candidates, not price, entitlement, or installation claims."""
    from modstore_server.solution_manifest import _kind, _SAFE_ID
    from modstore_server.solution_advisor_catalog import _terms

    if db is None:
        raise CatalogLookupUnavailable("方案目录暂不可用")
    try:
        system_ids = public_system_ids()
        source = _source_manifests()
        rows = db.query(CatalogItem).filter(
            *_market_catalog_visibility_filters(),
            CatalogItem.artifact.in_(("mod", "employee_pack")),
            (CatalogItem.delist_reason == "") | (CatalogItem.delist_reason.is_(None)),
        ).order_by(CatalogItem.id).limit(_MAX_ROWS + 1).all()
        packages = {}
        conflicts = set()
        for row in load_store(strict=True)["packages"]:
            if not isinstance(row, dict):
                continue
            key = (row.get("id"), row.get("version"))
            if not all(isinstance(v, str) for v in key):
                continue
            if key in packages and packages[key] != row:
                conflicts.add(key)
            packages[key] = row
        candidates = {}
        for pid, manifest in source.items():
            if not _SAFE_ID.fullmatch(pid):
                continue
            candidates[pid] = _summary(
                manifest, _kind(manifest, manifest.get("artifact") or "mod", system_ids=system_ids),
                "公开源码候选，尚未核实可交付",
            )
        for row in rows[:_MAX_ROWS]:
            key = (row.pkg_id, row.version)
            record = packages.get(key)
            if key in conflicts or not record or not _visible(record) or not _SAFE_ID.fullmatch(row.pkg_id):
                continue
            if record.get("sha256") != row.sha256 or record.get("release_channel", "stable") != "stable":
                continue
            # Public listing metadata is only a planning hint. Selected items
            # are re-read and signature-verified by build_manifest.
            metadata = {**record, "name": row.name, "description": record.get("description") or row.description}
            kind = _kind(metadata, row.artifact, system_ids=system_ids)
            candidates[row.pkg_id] = _summary(metadata, kind, "公开商品候选，待核验制品与权益")
        words = _terms(" ".join(questions[-3:]))
        ordered = sorted(candidates.values(), key=lambda v: (
            -sum(word in (" ".join((v["id"], v["name"], v["description"], *v["tags"]))).lower()
                 for word in words), v["id"],
        ))
        selected = []
        size = 0
        for candidate in ordered:
            cost = len(json.dumps(candidate, ensure_ascii=False))
            if size + cost > _MAX_CONTEXT_CHARS:
                continue
            selected.append(candidate)
            size += cost
        return {
            "candidates": selected,
            "truncated": len(rows) > _MAX_ROWS or len(selected) != len(ordered),
            "public_source_available": _host_source_root() is not None,
            "customer_installed_state": "未绑定客户工作区；仅复用客户明确告知的现有系统，不推定已装或已授权",
        }
    except RECOVERABLE_ERRORS as exc:
        raise CatalogLookupUnavailable("方案能力目录暂不可用") from exc
