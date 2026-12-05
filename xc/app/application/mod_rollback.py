"""Request an exact, previously installed signed Mod version under the install lock."""

from __future__ import annotations

import json
import tempfile
import uuid
import zipfile
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request

from app.application.mod_uninstall import _is_admin, _is_global_or_legacy_manifest
from app.application.tenant_workspace_prefs import resolve_workspace_owner_id
from app.infrastructure.auth.dependencies import get_logged_in_user, session_id_from_request
from app.infrastructure.mods import install_receipts as installs
from app.infrastructure.mods import mod_manager
from app.infrastructure.mods.enterprise_entitlement_restore import (
    restore_entitlements_from_session_id,
)
from app.infrastructure.mods.management.activation import mod_allowed_for_api_load
from app.infrastructure.mods.package import ModPackage, ModPackageError, ModSignatureError
from app.infrastructure.mods.publication_state import JOURNAL, recover_mod_state
from app.infrastructure.mods.state_lock import state_lock
from app.mod_sdk.product_skus import is_mod_blocked_for_sku
from app.mod_sdk.runtime_frontend import _verified_file, authorize_manifest_scope


def rollback_mod_for_request(
    request: Request, mod_id: str, versions: tuple[str, str] | None
) -> dict[str, Any]:
    user = get_logged_in_user(request)
    owner = resolve_workspace_owner_id(request, user)
    if not installs._ID.fullmatch(mod_id) or (
        versions and (not all(versions) or versions[0] == versions[1])
    ):
        raise HTTPException(400, "扩展编号或回滚版本无效")
    if mod_manager.is_mods_disabled() or is_mod_blocked_for_sku(mod_id):
        raise HTTPException(403, "当前产品不允许加载此扩展")
    session = session_id_from_request(request)
    restore_entitlements_from_session_id(session)
    if not mod_allowed_for_api_load(mod_id, session):
        raise HTTPException(403, "当前账号未开通此扩展")

    root = installs._root(mod_manager.get_mod_manager().mods_root)
    try:
        if (
            versions is None
            and not (root / ".install-receipts" / mod_id / "receipt.json").is_file()
        ):
            raise HTTPException(409, "当前安装缺少有效签名收据")
        state = installs._state_dir(root, mod_id)
        with installs._LOCK, state_lock(state):
            if versions is not None:
                recover_mod_state(state)
            elif any(
                (state / name).exists() for name in (JOURNAL, ".uninstalling", ".uninstalled")
            ):
                raise HTTPException(409, "扩展安装状态待恢复")
            current = installs.read_verified_install(mod_id, mods_root=str(root))
            if not current:
                raise HTTPException(409, "当前安装缺少有效签名收据")
            installed_owner = current.get("owner_scope")
            if (installed_owner and installed_owner != owner) or (
                not installed_owner and not _is_admin(user)
            ):
                raise HTTPException(403, "当前账号无权回滚此扩展")
            previous = installs._previous_active(current)
            if not previous:
                raise HTTPException(409, "缺少已验证的上一版本")
            from_version = current["package_version"]
            to_version = previous["package_version"]
            if versions and versions != (from_version, to_version):
                raise HTTPException(409, "当前版本或已验证的上一版本与请求不符")
            signed = installs._verified_archive(state, mod_id, previous)
            if not signed:
                raise HTTPException(409, "上一版本的签名归档不可用")
            previous_manifest, files = signed
            # Recheck both signed manifests against the current account. A historical
            # receipt by itself is not an entitlement.
            current_manifest = json.loads(_verified_file(current, "manifest.json"))
            for manifest in (current_manifest, previous_manifest):
                if not installed_owner and not _is_global_or_legacy_manifest(manifest):
                    raise HTTPException(403, "无法确认全局扩展归属")
                if installed_owner:
                    authorize_manifest_scope(
                        request, mod_id, manifest, installed_owner, owner or ""
                    )

            active = None
            if current["requires_restart"]:
                active = installs.read_verified_active_install(mod_id, mods_root=str(root))
                if not active:
                    raise HTTPException(409, "当前运行目录与上一版本签名不符")
            if versions is None:
                return {
                    "success": True,
                    "data": {
                        "from_version": from_version,
                        "to_version": to_version,
                        "cancel_pending": bool(active),
                    },
                }

            if active:
                # Withdraw the pending tree and restore its verified active receipt.
                installs._publish_tree(
                    Path(current["installed_root"]),
                    state / ("previous-" + uuid.uuid4().hex),
                    state,
                    installs._receipt_snapshot(active, keep_previous=True),
                )
                restart = False
            else:
                digest = previous["package_sha256"]
                destination = state / ("pending-" + digest)
                archive = state / (digest + ".zip")
                with tempfile.TemporaryDirectory(prefix=".mod-rollback-", dir=root) as temp:
                    source, _ = ModPackage.extract_package(
                        str(archive), temp, verify_signature=True
                    )
                    if not installs._files_match(Path(source), files):
                        raise HTTPException(409, "上一版本文件与签名不符")
                    row = dict(
                        installs._receipt_snapshot(previous),
                        installed_root=str(destination),
                        requires_restart=True,
                        install_process_id=installs.PROCESS_ID,
                        runtime_process_id="",
                        runtime_status="restart_required",
                        previous_active=installs._receipt_snapshot(current, keep_previous=True),
                    )
                    installs._publish_tree(Path(source), destination, state, row)
                restart = True
    except (OSError, ValueError, ModPackageError, ModSignatureError, zipfile.BadZipFile):
        raise HTTPException(409, "扩展状态已变化或文件暂不可用，请核对后重试") from None

    return {
        "success": True,
        "data": {"id": mod_id, "version": to_version, "requires_restart": restart},
        "message": "上一版本已暂存，重启后生效" if restart else "已撤销待生效更新",
    }
