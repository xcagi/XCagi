"""编制矩阵 ID 加载（与 MODstore duty_roster / AdminDutyEmployeeGraph 对齐）。"""

from __future__ import annotations

import json
from functools import lru_cache
from typing import Any

from app.mod_sdk.host_profile import read_config_object as _read_json
from app.mod_sdk.host_profile import resolve_fhd_config_dir
from app.utils.path_io.modstore_catalog import (
    candidate_duty_registry_paths as _candidate_duty_registry_paths,
)


def _collect_ids_from_blocks(blocks: dict[str, Any]) -> list[str]:
    ids: list[str] = []
    for block in blocks.values():
        if not isinstance(block, dict):
            continue
        raw = block.get("ids")
        if isinstance(raw, list):
            ids.extend(str(x).strip() for x in raw if str(x).strip())
        subzones = block.get("subzones")
        if isinstance(subzones, dict):
            ids.extend(_collect_ids_from_blocks(subzones))
    return ids


@lru_cache(maxsize=1)
def load_duty_roster_document() -> dict[str, Any]:
    cfg = resolve_fhd_config_dir()
    if cfg is not None:
        doc = _read_json(cfg / "duty_roster.json")
        if doc and (isinstance(doc.get("areas"), dict) or isinstance(doc.get("departments"), dict)):
            return doc
    return {"schema_version": 1, "areas": {}}


def retired_duty_employee_ids() -> frozenset[str]:
    return frozenset(load_duty_roster_document().get("retired_employee_ids", ()))


def is_retired_duty_employee_id(pkg_id: str) -> bool:
    return str(pkg_id or "").strip().lower() in retired_duty_employee_ids()


def current_workflow_employees(members: list[Any]) -> list[Any]:
    """Project active seats from a manifest, including legacy lists of plain IDs."""
    return [
        member
        for member in members
        if not is_retired_duty_employee_id(
            member.get("id") if isinstance(member, dict) else member
        )
    ]


def all_planned_duty_employee_ids() -> frozenset[str]:
    doc = load_duty_roster_document()
    ids: list[str] = []
    areas = doc.get("areas") or {}
    if isinstance(areas, dict):
        ids.extend(_collect_ids_from_blocks(areas))
    if not ids:
        departments = doc.get("departments") or {}
        if isinstance(departments, dict):
            ids.extend(_collect_ids_from_blocks(departments))
    return frozenset(ids)


def load_departments() -> dict[str, Any]:
    doc = load_duty_roster_document()
    departments = doc.get("departments")
    return departments if isinstance(departments, dict) else {}


def primary_department_for_pkg(pkg_id: str) -> str | None:
    """返回 pkg_id 首次出现的部门 five_line_id（编制主归属）。"""
    pid = str(pkg_id or "").strip()
    if not pid:
        return None
    for dept_key, dept in load_departments().items():
        if not isinstance(dept, dict):
            continue
        five_line = str(dept.get("five_line_id") or dept_key)
        subzones = dept.get("subzones") or {}
        if not isinstance(subzones, dict):
            continue
        for block in subzones.values():
            if not isinstance(block, dict):
                continue
            raw = block.get("ids")
            if isinstance(raw, list) and pid in raw:
                return five_line
    return None


def load_duty_employee_records() -> list[dict[str, Any]]:
    """加载编制员工展示元数据注册表（duty_employee_registry.json）。

    返回 packages 数组；文件不存在时返回空列表。员工 ID 与部门归属的 SSOT 是
    ``config/duty_roster.json``。
    """
    for path in _candidate_duty_registry_paths():
        try:
            if not path.is_file():
                continue
            raw = json.loads(path.read_text(encoding="utf-8"))
            packages = raw.get("packages") if isinstance(raw, dict) else []
            if isinstance(packages, list):
                retired = retired_duty_employee_ids()
                return [p for p in packages if isinstance(p, dict)
                        and str(p.get("id") or p.get("pkg_id") or "").lower() not in retired]
        except (OSError, json.JSONDecodeError):
            continue
    return []


__all__ = [
    "load_duty_roster_document",
    "all_planned_duty_employee_ids",
    "current_workflow_employees",
    "load_departments",
    "load_duty_employee_records",
    "primary_department_for_pkg",
]
