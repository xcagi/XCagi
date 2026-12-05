"""运维闭环状态聚合：MODstore 值班 health + 本地 employee_pack 安装对照。"""

from __future__ import annotations

import json
import os
from typing import Any

from app.mod_sdk.duty_roster import all_planned_duty_employee_ids, load_duty_roster_document
from app.utils.operational_errors import RECOVERABLE_ERRORS


def _present_employee_pack_ids(mods_root: str) -> set[str]:
    """列出 mods/_employees 下真实存在的员工包，不套执行面准入过滤，避免把已在磁盘上的控制面包误报缺失。"""
    ids: set[str] = set()
    try:
        from app.infrastructure.mods.artifact_constants import (
            ARTIFACT_EMPLOYEE_PACK,
            normalize_artifact,
        )
        from app.infrastructure.mods.employee_registry import employees_root

        root = employees_root(mods_root)
        if not os.path.isdir(root):
            return ids
        for name in sorted(os.listdir(root)):
            manifest = os.path.join(root, name, "manifest.json")
            if not os.path.isfile(manifest):
                continue
            try:
                with open(manifest, encoding="utf-8") as fh:
                    data = json.load(fh)
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(data, dict) or normalize_artifact(data) != ARTIFACT_EMPLOYEE_PACK:
                continue
            pid = str(data.get("id") or name).strip() or name
            ids.add(pid)
    except RECOVERABLE_ERRORS:
        pass
    return ids


def _installed_employee_pack_ids() -> set[str]:
    """扫描所有 mods search roots 下的 `_employees/`，避免主 mods_root 副本残缺时误报缺岗。"""
    ids: set[str] = set()
    try:
        from app.infrastructure.mods.employee_registry import EmployeeRegistry
        from app.infrastructure.mods.mod_manager import get_mod_manager

        mgr = get_mod_manager()
        # 主 mods_root + 仓库内其它 mods 目录（去重，主目录优先）
        roots: list[str] = []
        try:
            roots = list(mgr.all_mods_roots() or [])
        except RECOVERABLE_ERRORS:
            pass
        if not roots:
            primary = getattr(mgr, "mods_root", None)
            if primary:
                roots = [primary]
        for mods_root in roots:
            if not mods_root:
                continue
            ids |= _present_employee_pack_ids(mods_root)
            registry = EmployeeRegistry(mods_root)
            for pack in registry.list_packs():
                pid = str(pack.get("id") or "").strip()
                if pid:
                    ids.add(pid)
    except RECOVERABLE_ERRORS:
        pass
    try:
        from app.infrastructure.mods.mod_manager import get_mod_manager

        mm = get_mod_manager()
        for mod in mm.list_loaded_mods() or []:
            if str(getattr(mod, "artifact", "") or "").strip().lower() == "employee_pack":
                pid = str(getattr(mod, "id", "") or "").strip()
                if pid:
                    ids.add(pid)
    except RECOVERABLE_ERRORS:
        pass
    return ids


def _duty_employee_area_map() -> dict[str, dict[str, str]]:
    areas = load_duty_roster_document().get("areas") or {}
    out: dict[str, dict[str, str]] = {}
    if not isinstance(areas, dict):
        return out
    for key, block in areas.items():
        if not isinstance(block, dict):
            continue
        label = str(block.get("label") or key).strip() or key
        raw_ids = block.get("ids")
        if not isinstance(raw_ids, list):
            continue
        for pid in raw_ids:
            employee_id = str(pid or "").strip()
            if employee_id:
                out[employee_id] = {"area_key": str(key), "area_label": label}
    return out


def _build_roster_rows(
    planned: list[str],
    *,
    missing_remote_set: set[str],
    local_packs: set[str],
    area_map: dict[str, dict[str, str]],
    catalog_verified: bool = True,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for employee_id in planned:
        in_catalog = employee_id not in missing_remote_set if catalog_verified else None
        local_installed = employee_id in local_packs
        area = area_map.get(employee_id) or {}
        rows.append(
            {
                "id": employee_id,
                "area_key": area.get("area_key", ""),
                "area_label": area.get("area_label", ""),
                "in_catalog": in_catalog,
                "local_installed": local_installed,
                "needs_action": (not in_catalog) or (in_catalog and not local_installed),
            }
        )
    return rows


def build_ops_closure_status(remote_health: dict[str, Any] | None) -> dict[str, Any]:
    health = remote_health if isinstance(remote_health, dict) else {}
    staffing = health.get("staffing") if isinstance(health.get("staffing"), dict) else {}
    cr = health.get("change_requests") if isinstance(health.get("change_requests"), dict) else {}
    planned = sorted(all_planned_duty_employee_ids())
    planned_set = set(planned)
    local_packs = _installed_employee_pack_ids()

    # Local-only and partial health responses cannot prove catalog or change-request state.
    remote_source_ok = (
        bool(health)
        and health.get("ok") is not False
        and health.get("success") is not False
        and not health.get("error")
        and health.get("source") != "local"
    )
    raw_missing = staffing.get("missing_employees")
    valid_missing = isinstance(raw_missing, list) and all(
        isinstance(pid, str) and pid.strip() and pid == pid.strip() for pid in raw_missing
    )
    reported_missing = sorted(set(raw_missing)) if valid_missing else []
    remote_planned = staffing.get("planned_count")
    remote_registered = staffing.get("registered_count")
    catalog_verified = (
        remote_source_ok
        and bool(planned)
        and not staffing.get("error")
        and valid_missing
        and len(raw_missing) == len(reported_missing)
        and set(reported_missing) <= planned_set
        and type(remote_planned) is int
        and remote_planned == len(planned)
        and type(remote_registered) is int
        and remote_registered == len(planned) - len(reported_missing)
    )
    pending = cr.get("pending")
    change_requests_verified = (
        remote_source_ok and not cr.get("error") and type(pending) is int and pending >= 0
    )
    remote_verified = catalog_verified and change_requests_verified
    missing_remote = reported_missing if catalog_verified else []
    missing_remote_set = set(missing_remote)
    registered = [pid for pid in planned if pid not in missing_remote_set] if catalog_verified else []
    # Local absence is observable even when catalog registration is unknown.
    missing_local = [
        pid for pid in planned if pid not in local_packs and pid not in missing_remote_set
    ]
    roster_rows = _build_roster_rows(
        planned,
        missing_remote_set=missing_remote_set,
        local_packs=local_packs,
        area_map=_duty_employee_area_map(),
        catalog_verified=catalog_verified,
    )
    blockers: list[dict[str, Any]] = []
    if not catalog_verified:
        blockers.append({"code": "REMOTE_STAFFING_UNVERIFIED", "count": 1})
    if not change_requests_verified:
        blockers.append({"code": "CHANGE_REQUESTS_UNVERIFIED", "count": 1})
    if missing_remote:
        blockers.append(
            {
                "code": "REMOTE_STAFFING_GAP",
                "count": len(missing_remote),
                "employee_ids": missing_remote[:50],
            }
        )
    if missing_local:
        blockers.append(
            {
                "code": "LOCAL_EMPLOYEE_PACK_MISSING",
                "count": len(missing_local),
                "employee_ids": missing_local[:50],
            }
        )
    pending_cr = pending if change_requests_verified else 0
    if pending_cr > 0:
        blockers.append({"code": "PENDING_CHANGE_REQUESTS", "count": pending_cr})
    deliverable = remote_verified and not blockers
    staffing_local = {
        **staffing,
        "planned_count": len(planned),
        "registered_count": len(registered) if catalog_verified else None,
        "missing_employees": missing_remote if catalog_verified else None,
        "remote_planned_count": remote_planned,
        "remote_registered_count": remote_registered,
    }
    planned_local_installed = [pid for pid in planned if pid in local_packs]
    extra_local_packs = sorted(local_packs - set(planned))
    actions = (
        _next_actions(missing_remote, missing_local, pending_cr)
        if remote_verified
        else ["先核对远端编制与待审变更的原始状态，再执行补齐操作"]
    )
    return {
        "deliverable": deliverable,
        "remote_verified": remote_verified,
        "catalog_verified": catalog_verified,
        "change_requests_verified": change_requests_verified,
        "gap_count": sum(row["count"] for row in blockers),
        "remote_health": health,
        "staffing": staffing_local,
        "planned_employee_ids": planned,
        "registered_employee_ids": registered,
        "local_employee_pack_ids": sorted(local_packs),
        "planned_local_installed_count": len(planned_local_installed),
        "extra_local_employee_pack_ids": extra_local_packs,
        "missing_remote_employees": missing_remote,
        "missing_local_employee_packs": missing_local,
        "roster_rows": roster_rows,
        "blockers": blockers,
        "next_actions": actions,
    }


def _next_actions(
    missing_remote: list[str], missing_local: list[str], pending_cr: int
) -> list[str]:
    actions: list[str] = []
    if missing_remote:
        actions.append("POST /api/xcmax/ops/staffing/onboard 补登记编制员工到 Catalog")
    if missing_local:
        actions.append("POST /api/xcmax/ops/staffing/install-local 将已上架员工包装到本地")
    if pending_cr:
        actions.append("在 MODstore 管理员页处理待审 Change Request")
    if not actions:
        actions.append("编制与本地安装均已就绪，可下达运维任务")
    return actions


__all__ = ["build_ops_closure_status"]
