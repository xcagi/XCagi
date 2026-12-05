"""Authenticated, owner-scoped removal of locally installed Mods."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request

from app.application.tenant_workspace_prefs import resolve_workspace_owner_id
from app.infrastructure.auth.dependencies import get_logged_in_user
from app.infrastructure.mods import install_receipts
from app.infrastructure.mods.state_lock import state_lock
from app.infrastructure.mods.uninstall_state import retire_signed_install


def _is_admin(user: object) -> bool:
    """Match the host's verified admin dependency; market flags are not roles."""
    return str(getattr(user, "tier", "") or "").strip() == "admin"


def _child_entry(parent: Path, name: str) -> Path | None:
    """Return an existing direct child by name without joining caller data.

    The path comes from the directory listing, so a caller-supplied Mod id can
    never become a path expression. Symlinks are returned for the callers'
    explicit lstat checks, never followed silently.
    """
    try:
        with os.scandir(parent) as entries:
            for item in entries:
                if item.name == name:
                    return Path(item.path)
    except OSError:
        return None
    return None


def _read_manifest(directory: Path, mod_id: str) -> dict[str, Any] | None:
    if directory.is_symlink() or not directory.is_dir():
        return None
    manifest_path = directory / "manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        return None
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return None
    if not isinstance(manifest, dict):
        return None
    declared_id = str(manifest.get("id") or "").strip()
    if declared_id and declared_id != mod_id:
        return None
    return manifest


def _is_global_or_legacy_manifest(manifest: dict[str, Any] | None) -> bool:
    if not manifest:
        return False
    scope = str(manifest.get("scope") or "").strip().lower()
    if scope not in {"", "global"}:
        return False
    if str(manifest.get("entitlement_mod_id") or "").strip():
        return False
    if "public_listing" in manifest and manifest["public_listing"] is not True:
        return False
    if str(manifest.get("visibility") or "").strip().lower() not in {
        "",
        "public",
        "global",
    }:
        return False
    if any(manifest.get(key) for key in ("owner_scope", "owner_user_id", "delivery_owner_user_id")):
        return False
    return True


def _manifest_for_legacy_install(root: Path, mod_id: str) -> dict[str, Any] | None:
    # Employee packs use the host-global _employees directory; regular Mods use
    # the host Mod root. Neither path is selected by caller-supplied owner data.
    for parent in (root, root / "_employees"):
        directory = _child_entry(parent, mod_id)
        if directory is not None:
            manifest = _read_manifest(directory, mod_id)
            if manifest is not None:
                return manifest
    return None


def uninstall_mod_for_request(request: Request, mod_id: str) -> tuple[bool, str]:
    """Authorize and perform the same local uninstall for both host API routes.

    Account-owned signed installs are removable only by their bound owner. An
    unowned global/legacy install is an explicit administrator-only operation.
    A present but unverifiable receipt fails closed for every role.
    """
    user = get_logged_in_user(request)
    owner = resolve_workspace_owner_id(request, user)
    admin = _is_admin(user)
    if not owner and not admin:
        raise HTTPException(status_code=403, detail="无法确认扩展安装归属")

    mod_id = str(mod_id or "").strip()
    if not mod_id:
        raise HTTPException(status_code=400, detail="缺少 mod_id")
    if not install_receipts._ID.fullmatch(mod_id):
        raise HTTPException(status_code=400, detail="无效的扩展包编号")

    from app.infrastructure.mods.mod_manager import get_mod_manager

    manager = get_mod_manager()
    root = install_receipts._root(str(manager.mods_root))
    try:
        receipts_root = root / ".install-receipts"
        # An unknown id should not create persistent per-Mod state.
        if not receipts_root.is_symlink() and all(
            _child_entry(parent, mod_id) is None
            for parent in (receipts_root, root, root / "_employees")
        ):
            return False, f"MOD {mod_id} 未加载或不存在"
        state = install_receipts._state_dir(root, mod_id)
        with install_receipts._LOCK, state_lock(state):
            install_receipts.recover_mod_state(state)
            mod_dir = _child_entry(root, mod_id)
            employee_dir = _child_entry(root / "_employees", mod_id)
            if mod_dir is not None and employee_dir is not None:
                raise HTTPException(status_code=409, detail="扩展安装位置存在歧义，拒绝卸载")
            receipt_path = state / "receipt.json"
            if receipt_path.is_symlink():
                raise HTTPException(status_code=409, detail="安装收据路径无效，拒绝卸载")

            if not receipt_path.exists():
                manifest = _manifest_for_legacy_install(root, mod_id)
                if not manifest:
                    return False, f"MOD {mod_id} 未加载或不存在"
                if not admin or not _is_global_or_legacy_manifest(manifest):
                    raise HTTPException(
                        status_code=403, detail="旧包归属或卸载权限未通过校验，拒绝删除"
                    )
                return manager.uninstall_mod(mod_id, remove_files=True)

            install = install_receipts.read_verified_install(mod_id, mods_root=str(root))
            if not install or employee_dir is not None:
                raise HTTPException(status_code=409, detail="安装收据或签名校验失败，拒绝卸载")
            installed_owner = str(install.get("owner_scope") or "").strip()
            if installed_owner:
                if installed_owner != owner:
                    raise HTTPException(status_code=403, detail="当前账号无权卸载此账号扩展")
            elif not admin or not _is_global_or_legacy_manifest(
                _read_manifest(Path(install["installed_root"]), mod_id)
            ):
                raise HTTPException(
                    status_code=403, detail="扩展归属或卸载权限未通过校验，拒绝删除"
                )
            if install.get("requires_restart") and mod_dir is not None:
                if not install_receipts.read_verified_active_install(mod_id, mods_root=str(root)):
                    raise HTTPException(status_code=409, detail="无法核验当前运行版本，拒绝卸载")
            return retire_signed_install(state, mod_dir, manager.unload_mod)
    except (OSError, ValueError):
        raise HTTPException(status_code=409, detail="安装状态不可用，请核对后重试") from None
