"""考勤转换相关能力（SDK re-export）。

供 ``attendance-industry`` Mod 及 legacy ``taiyangniao-pro`` 使用。考勤转换引擎的
唯一正本是 ``xc/mods/system/attendance-industry/backend/attendance_engine/``
；本模块通过
mods root 解析加载它（仓库与打包桌面端同源），未安装时降级为显式 RuntimeError。
"""

from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.infrastructure.mods.management.backend import _MOD_IMPORT_LOCK

if TYPE_CHECKING:
    from attendance_engine.convert import convert_attendance_file
    from attendance_engine.parser import parse_attendance_workbook
    from attendance_engine.paths import attendance_workspace_root

_ENGINE_MOD_ID = "attendance-industry"


def ensure_attendance_engine_on_path() -> str:
    """解析 attendance-industry 的 backend 目录并插入 sys.path，返回该目录。

    复用 mod_manager 的 mods root 解析（``XCAGI_MODS_ROOT`` env → 包相邻目录 →
    仓库布局），与 mod 加载同源。幂等：已在 sys.path 时不重复插入。
    """
    from app.infrastructure.mods import mod_manager as _mm

    source = _mm.get_mod_manager().resolve_mod_directory(_ENGINE_MOD_ID)
    if source:
        backend = _mm._backend_path_for_mod(source)
        if os.path.isdir(backend):
            with _MOD_IMPORT_LOCK:
                package = Path(backend) / "attendance_engine"
                current = sys.modules.get("attendance_engine")
                origin = getattr(current, "__file__", None)
                active = origin and Path(origin).resolve().parent == package.resolve()
                if not active and (package / "__init__.py").is_file():
                    if origin:
                        # Keep in-flight references intact. Only retire the old
                        # engine namespace, not the entire Mod or its routes.
                        for name in tuple(sys.modules):
                            if name == "attendance_engine" or name.startswith("attendance_engine."):
                                sys.modules.pop(name, None)
                        importlib.invalidate_caches()
                    # A previously active installation may already be farther
                    # down sys.path, behind another copy of the same package.
                    if backend in sys.path and sys.path[0] != backend:
                        sys.path.remove(backend)
                if backend not in sys.path:
                    sys.path.insert(0, backend)
            return backend
    raise ModuleNotFoundError(f"{_ENGINE_MOD_ID} mod 未安装（考勤引擎不可用）")


def _engine_export(module: str, name: str) -> Any:
    with _MOD_IMPORT_LOCK:
        package = Path(ensure_attendance_engine_on_path()) / "attendance_engine"
        if not (package / "__init__.py").is_file():
            raise ModuleNotFoundError("attendance-industry 缺少考勤引擎")
        loaded = importlib.import_module(f"attendance_engine.{module}")
        if Path(loaded.__file__).resolve().parent != package.resolve():
            raise ImportError("考勤引擎与当前安装目录不一致")
        return getattr(loaded, name)


_EXPORTS = {
    "convert_attendance_file": ("convert", "转换"),
    "attendance_workspace_root": ("paths", "工作区"),
    "parse_attendance_workbook": ("parser", "解析"),
}


def __getattr__(name: str) -> Any:
    # Resolve on access so unloading/replacing the Mod also refreshes SDK exports.
    if name not in _EXPORTS:
        raise AttributeError(name)
    module, label = _EXPORTS[name]
    try:
        return _engine_export(module, name)
    except ModuleNotFoundError:

        def unavailable(*_args, **_kwargs):
            raise RuntimeError(
                f"attendance-industry mod 未安装（考勤{label}不可用）。请确认 attendance-industry 已安装。"
            )

        return unavailable


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_EXPORTS))


__all__ = [
    "attendance_workspace_root",
    "convert_attendance_file",
    "ensure_attendance_engine_on_path",
    "parse_attendance_workbook",
]
