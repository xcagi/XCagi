# mypy: disable-error-code="union-attr"
"""员工包运行时加载与 V2 解析。"""

from __future__ import annotations

import json
import os
import re
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

from sqlalchemy import or_
from sqlalchemy.orm import Session

from modstore_server.catalog_store import employee_pack_records_from_store, files_dir
from modstore_server.duty_employee_registry import get_duty_employee_record
from modstore_server.duty_roster import (
    employee_partition_meta,
    is_planned_duty_employee_pack,
    is_retired_duty_employee_id,
)
from modstore_server.employee_config_v2_adapter import (
    needs_executor_translation,
    translate_v2_to_executor_config,
)
from modstore_server.models import CatalogItem, Entitlement, User, UserMod, UserPlan
from modstore_server.operational_errors import RECOVERABLE_ERRORS
from modstore_server.services.employee import is_migrated_store_product

EXECUTOR_ACTION_HANDLERS = frozenset(
    {
        "echo",
        "llm_md",
        "http_request",
        "webhook",
        "data_sync",
        "direct_python",
        "wechat_notify",
        "openapi_tool",
        "fhd_business",
        "voice_output",
        "agent",
        "para_delegate",
        "cursor_delegate",
        "vibe_edit",
        "vibe_heal",
        "vibe_code",
        "doc_sync",
        "shell_exec",
        "ssh_exec",
        "specialized",
    }
)


def employee_pack_runtime_issues(pack: Dict[str, Any]) -> list[str]:
    """Validate that a catalog pack has a runnable implementation for its handlers."""
    manifest = pack.get("manifest") if isinstance(pack.get("manifest"), dict) else {}
    v2 = (
        manifest.get("employee_config_v2")
        if isinstance(manifest.get("employee_config_v2"), dict)
        else {}
    )
    actions = v2.get("actions") if isinstance(v2.get("actions"), dict) else {}
    handlers = actions.get("handlers") if isinstance(actions.get("handlers"), list) else []
    clean_handlers = [str(h).strip() for h in handlers if str(h).strip()]
    issues: list[str] = []
    if not clean_handlers:
        return ["员工包未声明 actions.handlers"]
    unknown = sorted(set(clean_handlers) - EXECUTOR_ACTION_HANDLERS)
    if unknown:
        issues.append("运行时不支持 handler: " + ", ".join(unknown))

    stored = str(pack.get("stored_filename") or "").strip()
    if not stored:
        issues.append("员工包缺少 stored_filename")
        return issues
    archive = files_dir() / stored
    if not archive.is_file():
        issues.append(f"员工包文件不存在: {stored}")
        return issues
    if "direct_python" not in clean_handlers:
        return issues

    pack_id = str(manifest.get("id") or pack.get("pack_id") or "").strip()
    direct = actions.get("direct_python") if isinstance(actions.get("direct_python"), dict) else {}
    module = str(direct.get("module") or "").strip()
    if not module:
        module = re.sub(r"[^a-z0-9_]+", "_", pack_id.lower()).strip("_")
    runtime_mod = re.sub(r"[^a-z0-9_]+", "_", pack_id.lower()).strip("_")
    if runtime_mod.endswith("_employee"):
        runtime_mod = runtime_mod[: -len("_employee")] or runtime_mod
    try:
        with zipfile.ZipFile(archive, "r") as zf:
            names = {n.replace("\\", "/") for n in zf.namelist()}
            root = f"{pack_id}/"
            employee_entry = f"{root}backend/employees/{module}.py"
            vendor_entry = f"{root}backend/vendor/{runtime_mod}/convert.py"
            if employee_entry not in names:
                issues.append(f"direct_python 入口缺失: backend/employees/{module}.py")
            elif str(direct.get("implementation") or "").strip() == "employee_module":
                if not str(direct.get("action") or "").strip():
                    issues.append("direct_python employee_module 未声明 action")
            else:
                source = zf.read(employee_entry).decode("utf-8", errors="replace")
                if "_DISPATCH" in source and not (
                    "'direct_python':" in source or '"direct_python":' in source
                ):
                    issues.append("direct_python 入口使用了不支持该 handler 的通用分发模板")
            if (
                str(direct.get("implementation") or "").strip() != "employee_module"
                and vendor_entry not in names
            ):
                issues.append(
                    f"direct_python vendor 运行时缺失: backend/vendor/{runtime_mod}/convert.py"
                )
    except (OSError, zipfile.BadZipFile):
        issues.append("员工包归档损坏或不可读取")
    return issues


def reviewed_duty_runtime_issues(employee_id: str) -> list[str]:
    """Validate the reviewed source runtime used by trusted system duties.

    Internal workforce execution is intentionally sourced from the reviewed FHD
    manifest tree, not a possibly older customer/store archive.  This validator
    checks the same handler vocabulary and the concrete employee-module entry.
    """

    from modstore_server.duty_workforce_contracts import (
        load_reviewed_duty_manifest,
        resolve_reviewed_duty_employee_root,
    )

    root = resolve_reviewed_duty_employee_root(employee_id)
    manifest = load_reviewed_duty_manifest(employee_id)
    v2 = (
        manifest.get("employee_config_v2")
        if isinstance(manifest.get("employee_config_v2"), dict)
        else {}
    )
    actions = v2.get("actions") if isinstance(v2.get("actions"), dict) else {}
    handlers = actions.get("handlers") if isinstance(actions.get("handlers"), list) else []
    clean_handlers = [str(handler).strip() for handler in handlers if str(handler).strip()]
    issues: list[str] = []
    if not clean_handlers:
        return ["受审岗位未声明 actions.handlers"]
    unknown = sorted(set(clean_handlers) - EXECUTOR_ACTION_HANDLERS)
    if unknown:
        issues.append("运行时不支持 handler: " + ", ".join(unknown))
    if "direct_python" not in clean_handlers:
        return issues

    direct = actions.get("direct_python") if isinstance(actions.get("direct_python"), dict) else {}
    pack_id = str(manifest.get("id") or employee_id).strip()
    module = str(direct.get("module") or "").strip()
    if not module:
        module = re.sub(r"[^a-z0-9_]+", "_", pack_id.lower()).strip("_")
    entry = Path(root) / "backend" / "employees" / f"{module}.py"
    if not entry.is_file():
        issues.append(f"direct_python 入口缺失: backend/employees/{module}.py")
    if (
        str(direct.get("implementation") or "").strip() == "employee_module"
        and not str(direct.get("action") or "").strip()
    ):
        issues.append("direct_python employee_module 未声明 action")
    return issues


def normalize_manifest_legacy_deepseek_to_auto(manifest: Dict[str, Any]) -> None:
    """入库较早的员工包 manifest 仍写死 ``deepseek``；与当前默认「自动」对齐（仅改内存中的解析结果）。"""
    if not isinstance(manifest, dict):
        return
    v2 = manifest.get("employee_config_v2")
    if not isinstance(v2, dict):
        return
    cog = v2.get("cognition")
    if not isinstance(cog, dict):
        return
    agent = cog.get("agent")
    if not isinstance(agent, dict):
        return
    model = agent.get("model")
    if not isinstance(model, dict):
        return
    if str(model.get("provider") or "").strip().lower() != "deepseek":
        return
    model["provider"] = "auto"
    model["model_name"] = "auto"


def load_employee_pack(session, pack_id: str) -> Dict[str, Any]:
    requested_id = str(pack_id or "").strip()
    if is_retired_duty_employee_id(requested_id):
        raise ValueError("员工岗位已退役")
    row = (
        session.query(CatalogItem)
        .filter(CatalogItem.pkg_id == requested_id, CatalogItem.artifact == "employee_pack")
        .first()
    )
    if row:
        pkg_id = str(row.pkg_id)
        name = str(row.name or pkg_id)
        version = str(row.version or "")
        stored_filename = str(row.stored_filename or "")
        sha256 = str(row.sha256 or "")
    else:
        duty_rec = (
            get_duty_employee_record(requested_id)
            if is_planned_duty_employee_pack(requested_id, "employee_pack")
            else None
        )
        if duty_rec:
            pkg_id = str(duty_rec.get("id") or duty_rec.get("pkg_id") or requested_id).strip()
            name = str(duty_rec.get("name") or pkg_id)
            version = str(duty_rec.get("version") or "")
            stored_filename = str(duty_rec.get("stored_filename") or "")
            sha256 = str(duty_rec.get("sha256") or "")
        else:
            rec = employee_pack_records_from_store().get(requested_id)
            if not isinstance(rec, dict):
                raise ValueError(f"员工包不存在: {pack_id}")
            pkg_id = str(rec.get("id") or requested_id).strip()
            name = (str(rec.get("name") or pkg_id).strip() or pkg_id)[:256]
            version = str(rec.get("version") or "1.0.0").strip() or "1.0.0"
            stored_filename = str(rec.get("stored_filename") or "").strip()
            sha256 = str(rec.get("sha256") or "")

    manifest: Dict[str, Any] = {"id": pkg_id, "name": name, "version": version}
    fn = (stored_filename or "").strip()
    if fn:
        path = files_dir() / fn
        if path.is_file() and path.suffix.lower() in (".xcemp", ".zip", ".xcmod"):
            try:
                with zipfile.ZipFile(path, "r") as zf:
                    names = {n.replace("\\", "/") for n in zf.namelist()}
                    preferred = f"{pack_id}/manifest.json"
                    inner = (
                        "manifest.json"
                        if "manifest.json" in names
                        else preferred
                        if preferred in names
                        else ""
                    )
                    if not inner:
                        candidates = sorted(
                            n for n in names if n.endswith("/manifest.json")
                        )
                        inner = candidates[0] if candidates else ""
                    if inner:
                        manifest = json.loads(zf.read(inner).decode("utf-8"))
                        normalize_manifest_legacy_deepseek_to_auto(manifest)
            except (
                OSError,
                zipfile.BadZipFile,
                json.JSONDecodeError,
                UnicodeDecodeError,
            ):
                pass
    archive_mtime = 0.0
    if fn:
        try:
            archive_mtime = float((files_dir() / fn).stat().st_mtime)
        except OSError:
            archive_mtime = 0.0
    if is_retired_duty_employee_id(manifest.get("id")):
        raise ValueError("员工岗位已退役")
    return {
        "pack_id": pkg_id,
        "name": name,
        "version": version,
        "stored_filename": stored_filename,
        "sha256": sha256,
        "archive_mtime": archive_mtime,
        "manifest": manifest,
        **employee_partition_meta(pkg_id, "employee_pack"),
    }


def accessible_employee_pack_ids(
    session: Session,
    user_id: int,
    pack_ids: Iterable[str],
    *,
    execute: bool = False,
    library_mod_ids: Optional[Dict[str, str]] = None,
) -> set[str]:
    """Resolve account visibility in bulk using persisted ownership and entitlements."""
    ids = {pid.strip() for pid in pack_ids if pid.strip() and not is_retired_duty_employee_id(pid)}
    if not ids:
        return set()
    user = session.query(User).filter(User.id == user_id).first()
    if not user or user.deleted_at is not None:
        return set()
    admin_access = ids if user.is_admin else set()
    if user.is_admin:
        if not execute:
            return ids
        admin_access = {pid for pid in ids if not is_migrated_store_product(pid)}
        ids = ids - admin_access
        if not ids:
            return admin_access
    ids = {pid for pid in ids if not is_planned_duty_employee_pack(pid, "employee_pack")}
    library_mod_ids = library_mod_ids or {}
    # Library content is authorized by its actual directory, never a manifest's
    # claim to the ID of an independently published catalog item.
    rows = (
        session.query(CatalogItem)
        .filter(
            CatalogItem.pkg_id.in_(ids - library_mod_ids.keys()),
            CatalogItem.artifact == "employee_pack",
        )
        .all()
    )
    now = datetime.now(UTC)
    entitled = {
        row[0]
        for row in session.query(Entitlement.catalog_id)
        .filter(
            Entitlement.user_id == user_id,
            Entitlement.catalog_id.in_([row.id for row in rows]),
            Entitlement.is_active.is_(True),
            or_(Entitlement.expires_at.is_(None), Entitlement.expires_at > now),
        )
        .all()
    }
    plan_active = False
    if execute and any(row.is_public and float(row.price or 0) > 0 for row in rows):
        plan = (
            session.query(UserPlan)
            .filter(
                UserPlan.user_id == user_id,
                UserPlan.is_active.is_(True),
                or_(UserPlan.expires_at.is_(None), UserPlan.expires_at > now),
            )
            .order_by(UserPlan.id.desc())
            .first()
        )
        plan_active = plan is not None
    allowed = {
        str(row.pkg_id)
        for row in rows
        if row.author_id == user_id
        or row.id in entitled
        or (row.is_public and (not execute or float(row.price or 0) <= 0 or plan_active))
    }
    uncatalogued = ids - {str(row.pkg_id) for row in rows}
    if uncatalogued:
        owned_mods = {
            row[0]
            for row in session.query(UserMod.mod_id)
            .filter(
                UserMod.user_id == user_id,
                UserMod.mod_id.in_([library_mod_ids.get(pid, pid) for pid in uncatalogued]),
            )
            .all()
        }
        allowed.update(pid for pid in uncatalogued if library_mod_ids.get(pid, pid) in owned_mods)
    return allowed | admin_access


def user_may_access_employee_pack(
    session: Session,
    user_id: int,
    pack_id: str,
    *,
    execute: bool = False,
    library_mod_id: Optional[str] = None,
) -> bool:
    return pack_id in accessible_employee_pack_ids(
        session,
        user_id,
        [pack_id],
        execute=execute,
        library_mod_ids={pack_id: library_mod_id} if library_mod_id else None,
    )


def library_manifest_fallback_enabled() -> bool:
    """未登记到 ``catalog_items`` / ``packages.json`` 时，是否允许从 Mod 库目录读取 ``manifest.json``。

    默认开启（``1``），便于「做员工」流水线 ``publish_to_catalog=False`` 后仍能打开工作台。
    账户入口仍须校验 ``UserMod`` 归属；可设 ``MODSTORE_EMPLOYEE_MANIFEST_LIBRARY_FALLBACK=0`` 完全关闭。
    """
    raw = (os.environ.get("MODSTORE_EMPLOYEE_MANIFEST_LIBRARY_FALLBACK") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _candidate_employee_pack_ids(pack_id: str) -> list[str]:
    raw = (pack_id or "").strip()
    if not raw:
        return []
    candidates = [raw]
    dashed = raw.replace("_", "-")
    underscored = raw.replace("-", "_")
    for item in (dashed, underscored, f"{dashed}-employee", f"{underscored}_employee"):
        if item and item not in candidates:
            candidates.append(item)
    return candidates


def load_employee_pack_resolved(
    session,
    pack_id: str,
    *,
    user_id: Optional[int] = None,
    execute: bool = False,
) -> Dict[str, Any]:
    """catalog_items / packages.json 优先；未登记时回退 Mod 库 manifest（与 employee_api 一致）。"""
    if is_retired_duty_employee_id(pack_id):
        raise ValueError("员工岗位已退役")
    candidates = [pid for pid in _candidate_employee_pack_ids(pack_id) if not is_retired_duty_employee_id(pid)]
    last_error: Optional[Exception] = None
    pack = None
    for candidate in candidates:
        try:
            pack = load_employee_pack(session, candidate)
            break
        except ValueError as exc:
            last_error = exc
    if pack is None:
        for candidate in candidates:
            pack = try_load_employee_pack_from_library(candidate)
            if pack:
                break
    if pack is not None:
        library_mod_id = pack.pop("_library_mod_id", None)
        if execute and not user_id and is_migrated_store_product(str(pack["pack_id"])):
            raise PermissionError("执行此商品需要当前账号的有效授权")
        if user_id is not None and not user_may_access_employee_pack(
            session, user_id, str(pack["pack_id"]), execute=execute, library_mod_id=library_mod_id
        ):
            raise PermissionError("您无权访问该员工包")
        return pack
    cand_txt = ", ".join(repr(c) for c in _candidate_employee_pack_ids(pack_id)) or "(无)"
    if library_manifest_fallback_enabled():
        lib_hint = "已在 Mod 库目录按上述 id 查找，未找到有效 manifest.json。"
    else:
        lib_hint = "已跳过 Mod 库查找（MODSTORE_EMPLOYEE_MANIFEST_LIBRARY_FALLBACK=0）。"
    raise ValueError(
        f"员工包不存在: 原始请求 id={pack_id!r}；已尝试: {cand_txt}。"
        f"未在 catalog_items / packages.json 登记。{lib_hint}"
        "请在工作台发布到目录、或运行 seed_*_employees.py --set-public --force。"
    ) from last_error


def try_load_employee_pack_from_library(pack_id: str) -> Optional[Dict[str, Any]]:
    """当目录无登记时，从 ``resolved_library(load_config())`` 下定位包目录并读取 ``manifest.json``。"""
    if not library_manifest_fallback_enabled():
        return None
    pid = str(pack_id or "").strip()
    if not pid or is_retired_duty_employee_id(pid):
        return None
    try:
        from modman.manifest_util import read_manifest
        from modman.repo_config import load_config, resolved_library
        from modman.store import find_mod_dir_by_manifest_id
    except RECOVERABLE_ERRORS:
        return None
    try:
        lib = resolved_library(load_config())
        lib.mkdir(parents=True, exist_ok=True)
        mod_dir = find_mod_dir_by_manifest_id(lib, pid)
    except (OSError, ValueError, FileNotFoundError):
        return None
    data, err = read_manifest(mod_dir)
    if err or not isinstance(data, dict):
        return None
    mid = str(data.get("id") or "").strip() or pid
    if is_retired_duty_employee_id(mid) or is_retired_duty_employee_id(mod_dir.name):
        return None
    name = str(data.get("name") or mid)[:256]
    version = str(data.get("version") or "1.0.0").strip() or "1.0.0"
    manifest = dict(data)
    normalize_manifest_legacy_deepseek_to_auto(manifest)
    return {
        "pack_id": mid,
        "_library_mod_id": mod_dir.name,
        "name": name,
        "version": version,
        "stored_filename": "",
        "manifest": manifest,
        **employee_partition_meta(mid, "employee_pack"),
    }


def parse_employee_config_v2(manifest: Dict[str, Any]) -> Dict[str, Any]:
    v2 = manifest.get("employee_config_v2") if isinstance(manifest, dict) else None
    if isinstance(v2, dict):
        if needs_executor_translation(v2):
            return translate_v2_to_executor_config(v2)
        return v2
    employee: Any = manifest.get("employee") if isinstance(manifest, dict) else {}
    if not isinstance(employee, dict):
        employee = {}
    label = employee.get("label") if isinstance(employee, dict) else None
    return {
        "perception": {"type": "text"},
        "memory": {"type": "session"},
        "cognition": {
            "system_prompt": f"你是员工助手：{label or (manifest.get('name') if isinstance(manifest, dict) else None) or 'assistant'}",
            "reasoning_mode": "default",
        },
        "actions": {"handlers": ["echo"]},
    }


def build_employee_context(employee_id: str, input_data: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "employee_id": employee_id,
        "input_data": input_data or {},
    }
