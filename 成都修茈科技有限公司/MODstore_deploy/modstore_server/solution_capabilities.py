"""Read-only planning projection of existing public MOD manifests and market metadata.

This is not an entitlement or install catalogue. Only the existing signed
package verification and account-bound delivery path can create install pins.
"""
from __future__ import annotations

import json
import re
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


def public_configuration_aliases() -> dict[str, str]:
    """Resolve precise business names against the existing system/industry IDs.

    Aliases are search hints only; the signed catalogue remains the sole
    source for install pins, availability and prices. Ambiguous aliases fail closed.
    """
    root = _host_source_root()
    if root is None:
        return {}
    baseline = _read_manifest(root / "config" / "industry_baseline.json")
    matches: dict[str, set[str]] = {}
    def add(alias, pid):
        if isinstance(alias, str) and isinstance(pid, str) and len(alias.strip()) >= 2:
            matches.setdefault(alias.strip().casefold(), set()).add(pid)

    # Conventional business names are not separate catalogue entries.
    names = {
        "xcagi-mes": ("MES", "生产管理", "生产执行管理", "生产计划", "生产工单"),
        "xcagi-qms": ("QMS", "质量管理", "质检管理", "食品质检", "质量检验", "来料检验", "成品检验"),
        "xcagi-wms": ("WMS", "仓储管理", "仓库管理", "仓储作业", "库存盘点", "批次库存"),
        "xcagi-scm": ("SCM", "供应链管理", "供应链协同", "净补货", "补货计划"),
        "xcagi-crm": ("CRM", "客户管理", "客户关系管理"),
        "xcagi-fms": ("FMS", "财务管理", "财务核算"),
        "xcagi-hrm": ("HRM", "人力资源管理"),
        "xcagi-bi": ("BI", "商业智能分析"),
        "xcagi-tms": ("TMS", "运输管理"),
        "xcagi-oa": ("OA", "办公自动化"),
        "xcagi-eam": ("EAM", "设备资产管理"),
        "xcagi-pms": ("PMS", "项目管理"),
    }
    allowed = baseline.get("system_mod_ids") or []
    for pid in allowed:
        if not isinstance(pid, str):
            continue
        for name in names.get(pid, ()):
            add(name, pid)
        add(pid, pid)
    industries = baseline.get("industry_packages") or {}
    opened = set(baseline.get("onboarding_open_industry_ids") or [])
    presets = _read_manifest(root / "config" / "industry_presets.json")
    options = presets.get("company_industry_catalog", {}).get("options", [])
    for option in options:
        if not isinstance(option, dict) or option.get("id") not in opened:
            continue
        row = industries.get(option["id"]) or {}
        pid = row.get("mod_id")
        if not isinstance(pid, str) or is_infrastructure_pkg(pid.lower()):
            continue
        aliases = [option["id"], option.get("name"), row.get("product_name"), *(option.get("aliases") or [])]
        for alias in aliases:
            if isinstance(alias, str):
                add(alias, pid)
                add(alias + "行业", pid)
                add(alias + "行业MOD", pid)
    return {alias: next(iter(ids)) for alias, ids in matches.items() if len(ids) == 1}


def public_configuration_candidates() -> dict[str, dict]:
    """Read public source capabilities and the existing onboarding baseline.

    An industry known to onboarding may lack a market publication. It remains
    a candidate, not a product that can be bought or installed.
    """
    from modstore_server.solution_manifest import _kind, _SAFE_ID

    system_ids = public_system_ids()
    result = {}
    for pid, record in _source_manifests().items():
        kind = _kind(record, record.get("artifact") or "mod", system_ids=system_ids)
        if kind and _SAFE_ID.fullmatch(pid):
            result[pid] = _summary(record, kind, "公开源码候选，尚未核实可交付")
    root = _host_source_root()
    if root is None:
        return result
    baseline = _read_manifest(root / "config" / "industry_baseline.json")
    industries = baseline.get("industry_packages") or {}
    for industry in baseline.get("onboarding_open_industry_ids") or []:
        record = industries.get(industry) or {}
        pid = record.get("mod_id")
        name = record.get("product_name")
        if (not isinstance(pid, str) or not _SAFE_ID.fullmatch(pid)
                or not isinstance(name, str) or pid in result
                or pid in system_ids or is_infrastructure_pkg(pid.lower())
                or is_restricted_market_package(pid, "mod")):
            continue
        # Do not expose the contents of non-public manifests. The public
        # onboarding identity and name are sufficient to propose the industry.
        result[pid] = {"id": pid, "name": name[:80], "type": "industry",
                       "description": str(record.get("note") or "")[:100],
                       "tags": [], "source": "行业配置候选，尚未核实可交付"}
    return result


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
        source = public_configuration_candidates()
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
        candidates = dict(source)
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
        # Keep business-specific candidates near the front even when the
        # first customer sentence contains company size and other background.
        words = set(word for turn in questions[-3:] for word in _terms(turn))
        requested_text = " ".join(questions[-3:]).casefold()
        direct = {pid for alias, pid in public_configuration_aliases().items()
                  if len(alias) >= 3 and alias in requested_text}
        ordered = sorted(candidates.values(), key=lambda v: (
            v["id"] not in direct,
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


def _configuration_lines(manifest: dict, selected: dict, pins: dict) -> list[str]:
    """Show a read-only configuration projection, never a second install manifest."""
    from modstore_server.solution_manifest import (
        _LABELS,
        _SAFE_ID,
        _customer_text,
        _semantic_terms,
        _yuan,
    )

    groups = {kind: [] for kind in _LABELS}
    aliases = public_configuration_aliases()
    candidates = public_configuration_candidates()
    by_name = {}
    for pid, row in candidates.items():
        by_name.setdefault(row["name"].casefold(), set()).add(pid)
    seen = set(pins)
    unresolved = []

    def display_name(name: str, pid: str, kind: str) -> str:
        if not name or name.casefold() == pid.casefold() or re.fullmatch(r"[a-z0-9]+(?:[-_.][a-z0-9]+)+", name):
            return "AI 员工（查看详情）" if kind == "employee" else "模块（查看详情）"
        return _customer_text(name)
    for pid, item in pins.items():
        row = selected[pid]
        name = display_name(item["name"], pid, item["kind"])
        groups[item["kind"]].append(
            f"- [{name}](/market/catalog/{row.id}) · {_yuan(row.price)} · 制品已核验，授权待确认"
        )
    for step in manifest["steps"]:
        for item in step["items"]:
            if item["status"] == "ready":
                continue
            for term in _semantic_terms(step["action"]):
                if aliases.get(term) in pins or any(term == key or term == pin["name"].casefold() for key, pin in pins.items()):
                    continue
                # A known source/baseline candidate is not a published offer.
                exact = by_name.get(term, set())
                pid = term if term in candidates else (next(iter(exact)) if len(exact) == 1 else aliases.get(term))
                if pid and pid in candidates:
                    if pid not in seen:
                        row = candidates[pid]
                        kind = row["type"]
                        if kind in groups:
                            name = display_name(row["name"], pid, kind)
                            groups[kind].append(f"- {name} · 现有配置候选，可交付版本及费用待核实")
                            seen.add(pid)
                elif not _SAFE_ID.fullmatch(term) and term not in unresolved:
                    unresolved.append(term)
    lines = ["", "## 系统配置清单", "",
             "**标准基础系统**",
             "- 新企业默认轻量 ERP（采购、销售、产品、客户、供应商、库存）；已有系统优先复用或接入，不强制重复安装。"]
    for kind, label in (("foundation", "基础 MOD"), ("system", "系统 MOD"), ("industry", "行业 MOD"),
                        ("custom", "定制 MOD"), ("employee", "AI 员工")):
        lines.extend(["", f"**{label}**"])
        if groups[kind]:
            lines.extend(groups[kind])
        elif kind == "custom":
            lines.append("- 无已确认定制商品；差异功能待评估。")
        else:
            lines.append("- 暂无已选或可核实的配置项，不代表需要另行购买。")
    if unresolved:
        lines.extend(["", "**待补充的业务能力**", "- " + "、".join(_customer_text(term) for term in unresolved)])
    lines.extend(["", "配置候选与已核验商品分开显示。只有已核验商品进入正式报价的安装清单；"
                  "购买、安装与授权均按原企业交付流程确认。"])
    return lines
