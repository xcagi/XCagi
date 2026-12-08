"""在仓库编辑源 ``xc/mods/`` 中定位 Mod 目录（兼容平铺与分层布局）。"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

# 编辑源分层容器；运行时导出目录仍为平铺。
MOD_SOURCE_LAYERS = ("industry", "bridge", "employees", "tools")


def mod_source_dir(mod_id: str, *, repo_root: Path | None = None) -> Path | None:
    """返回含 manifest.json 的 Mod 目录；找不到返回 None。"""
    mid = (mod_id or "").strip()
    if not mid:
        return None
    root = (repo_root or Path(__file__).resolve().parents[2]) / "mods"
    direct = root / mid
    if (direct / "manifest.json").is_file():
        return direct
    for layer in MOD_SOURCE_LAYERS:
        candidate = root / layer / mid
        if (candidate / "manifest.json").is_file():
            return candidate
    return None


def resolve_registered_or_source_mod_dir(mod_id: str) -> Path | None:
    """Resolve a registered manifest first, then the existing editable source.

    This legacy bridge contract deliberately does not scan unregistered disk
    directories; callers with that separate contract retain their resolver.
    """
    from app.utils.operational_errors import RECOVERABLE_ERRORS

    try:
        from app.infrastructure.mods.mod_manager import get_mod_manager

        meta = get_mod_manager().get_mod(mod_id)
        if meta and meta.mod_path and (Path(meta.mod_path) / "manifest.json").is_file():
            return Path(meta.mod_path)
    except RECOVERABLE_ERRORS:
        pass
    return mod_source_dir(mod_id)


def is_bridge_mod_installed(mod_id: str, resolve_mod_dir: Callable[[], Path | None]) -> bool:
    """Preserve the facade catalog-first installation probe and its caller-specific fallback."""
    from app.utils.operational_errors import RECOVERABLE_ERRORS

    try:
        from app.infrastructure.mods.mod_manager import get_mod_manager, is_mods_disabled

        if is_mods_disabled():
            return False
        for row in get_mod_manager().list_all_mods():
            if str(row.get("id") or "").strip() == mod_id:
                return True
    except RECOVERABLE_ERRORS:
        pass
    return resolve_mod_dir() is not None


def read_bridge_manifest(mod_dir: Path | None) -> dict[str, Any]:
    """Read a resolved bridge manifest, preserving the legacy empty-object contract."""
    from app.utils.operational_errors import RECOVERABLE_ERRORS

    if not mod_dir:
        return {}
    try:
        data = json.loads((mod_dir / "manifest.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except RECOVERABLE_ERRORS:
        return {}


__all__ = [
    "MOD_SOURCE_LAYERS",
    "is_bridge_mod_installed",
    "mod_source_dir",
    "read_bridge_manifest",
    "resolve_registered_or_source_mod_dir",
]
