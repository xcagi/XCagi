"""Load workflow tool entry points when consumers request them."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.application.tools.exports import handle_price_list_export as handle_price_list_export
    from app.application.tools.workflow import (
        execute_workflow_tool as execute_workflow_tool,
        get_workflow_tool_registry as get_workflow_tool_registry,
        handle_excel_analysis as handle_excel_analysis,
        resolve_safe_excel_path as resolve_safe_excel_path,
    )
    from app.domain.workflow_tool_action import _normalize_action as _normalize_action

_EXPORTS = {
    "_normalize_action": "app.domain.workflow_tool_action",
    "execute_workflow_tool": "app.application.tools.workflow",
    "get_workflow_tool_registry": "app.application.tools.workflow",
    "handle_excel_analysis": "app.application.tools.workflow",
    "handle_price_list_export": "app.application.tools.exports",
    "resolve_safe_excel_path": "app.application.tools.workflow",
}
__all__ = list(_EXPORTS)


def __getattr__(name: str) -> Any:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(import_module(module), name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | _EXPORTS.keys())
