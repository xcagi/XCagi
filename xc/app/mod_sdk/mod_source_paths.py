"""在仓库编辑源 ``xc/mods/`` 中定位 Mod 目录（兼容平铺与分层布局）。"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.mod_source_layout import MOD_SOURCE_LAYERS


@lru_cache(maxsize=256)
def _source_manifest_paths(root: Path, mod_id: str) -> tuple[tuple[Path, Path], ...]:
    """Reuse bounded path objects; existence and precedence remain live."""
    directories = (root / mod_id, *(root / layer / mod_id for layer in MOD_SOURCE_LAYERS))
    return tuple((directory, directory / "manifest.json") for directory in directories)


def mod_source_dir(mod_id: str, *, repo_root: Path | None = None) -> Path | None:
    """返回含 manifest.json 的 Mod 目录；找不到返回 None。"""
    mid = (mod_id or "").strip()
    if not mid:
        return None
    # Resolve the source location on every call, including symlink retargeting,
    # without repeatedly parsing its transient filename into pathlib's intern pool.
    if repo_root is None:
        source_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
        repo_root = Path(source_root)
    root = repo_root / "mods"
    for directory, manifest in _source_manifest_paths(root, mid):
        if manifest.is_file():
            return directory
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
