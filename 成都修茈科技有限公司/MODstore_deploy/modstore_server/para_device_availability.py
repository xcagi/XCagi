"""Occupancy reported by Para, scoped to the current maintenance invocation."""

from contextvars import ContextVar

maintenance_occupied_device: ContextVar[str] = ContextVar(
    "maintenance_occupied_device", default=""
)


def tool_is_occupied(tool: dict) -> bool:
    return bool(
        str(tool.get("currentTask") or tool.get("current_task") or "").strip()
        or str(tool.get("status") or "").strip().lower() in {"busy", "running"}
    )
