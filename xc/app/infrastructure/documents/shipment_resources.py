from __future__ import annotations

import hashlib
import importlib.util
import os
import sys
from dataclasses import dataclass
from threading import RLock

from app.utils.operational_errors import RECOVERABLE_ERRORS

_LOAD_LOCK = RLock()


@dataclass(frozen=True)
class LegacyGeneratorLoadResult:
    ShipmentDocumentGenerator: type
    PurchaseUnitInfo: type
    legacy_dir: str


def _resource_directories(caller_file: str) -> list[str]:
    current_dir = os.path.dirname(os.path.abspath(caller_file))
    project_root = os.path.dirname(os.path.dirname(os.path.dirname(current_dir)))

    try:
        from app.utils.path_io.path_utils import get_resource_path

        resources_ai_assistant_dir = get_resource_path("tools_legacy", "AI助手")
        resources_ai_assistant_alt = get_resource_path("ai_assistant")
    except RECOVERABLE_ERRORS:
        resources_ai_assistant_dir = None
        resources_ai_assistant_alt = None

    return [
        *([resources_ai_assistant_dir] if resources_ai_assistant_dir else []),
        *([resources_ai_assistant_alt] if resources_ai_assistant_alt else []),
        os.path.join(project_root, "AI助手"),
        os.path.join(project_root, "AI助手", "AI助手"),
        os.path.join(project_root, "AI 助手"),
        os.path.join(project_root, "AI 助手", "AI助手"),
        os.path.join(project_root, "AI助手2"),
    ]


def shipment_data_directory(*, caller_file: str) -> str:
    """Preserve the installed template, output and database root as data."""
    candidates = _resource_directories(caller_file)
    for directory in candidates:
        if os.path.isfile(os.path.join(directory, "shipment_document.py")):
            return directory
    return next((directory for directory in candidates if os.path.isdir(directory)), candidates[0])


def load_legacy_shipment_document_generator(*, caller_file: str) -> LegacyGeneratorLoadResult:
    """Explicit compatibility entry point for installations supplying a generator file."""
    possible_dirs = _resource_directories(caller_file)
    legacy_dir: str | None = None
    for dir_path in possible_dirs:
        if os.path.isdir(dir_path) and os.path.exists(
            os.path.join(dir_path, "shipment_document.py")
        ):
            legacy_dir = dir_path
            break

    if not legacy_dir:
        raise ImportError(
            f"未找到包含 shipment_document.py 的 AI 助手目录。可能的目录：{possible_dirs}"
        )

    legacy_file = os.path.join(legacy_dir, "shipment_document.py")
    resolved = os.path.normcase(os.path.realpath(legacy_file))
    module_name = "_xcagi_shipment_document_" + hashlib.sha256(os.fsencode(resolved)).hexdigest()
    # Cache by the selected file, not a generic top-level import name. Do not
    # change sys.path or execute a same-named module from another directory.
    with _LOAD_LOCK:
        module = sys.modules.get(module_name)
        if module is None:
            spec = importlib.util.spec_from_file_location(module_name, legacy_file)
            if not spec or not spec.loader:
                raise ImportError(f"无法创建导入 spec：{legacy_file}")
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            try:
                spec.loader.exec_module(module)
                if not hasattr(module, "ShipmentDocumentGenerator") or not hasattr(
                    module, "PurchaseUnitInfo"
                ):
                    raise ImportError("无法加载 ShipmentDocumentGenerator 或 PurchaseUnitInfo")
            except BaseException:
                # Undo partial registration, including an interrupted import.
                sys.modules.pop(module_name, None)
                raise
        return LegacyGeneratorLoadResult(
            ShipmentDocumentGenerator=module.ShipmentDocumentGenerator,
            PurchaseUnitInfo=module.PurchaseUnitInfo,
            legacy_dir=legacy_dir,
        )
