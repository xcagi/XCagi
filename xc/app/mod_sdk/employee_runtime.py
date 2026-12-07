"""employee_pack 安装后热加载：HTTP 路由 + Planner/workflow 工具注册表。"""

from __future__ import annotations

import logging
from dataclasses import asdict
from typing import Any

from fastapi import FastAPI

from app.utils.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)


def refresh_employee_pack_runtime(
    pack_id: str | None = None, *, app: FastAPI | None = None
) -> dict[str, Any]:
    """安装/卸载员工包后刷新路由与工具 registry 缓存。"""
    from app.application.tools.workflow import invalidate_workflow_tool_registry
    from app.mod_sdk.employee_tool_registry import build_employee_tools_status

    errors: list[str] = []
    routes = []
    try:
        from app.fastapi_app import get_fastapi_app
        from app.infrastructure.mods.mod_manager import get_mod_manager, load_employee_pack_routes

        routes = load_employee_pack_routes(
            app or get_fastapi_app(), get_mod_manager(), pack_id=pack_id
        )
    except RECOVERABLE_ERRORS:
        errors.append("routes")
        logger.warning("employee route refresh failed pack=%s", pack_id, exc_info=True)

    trigger_status: dict[str, Any] = {}
    try:
        from app.application.employee_runtime.triggers import refresh_employee_triggers

        trigger_status = refresh_employee_triggers(pack_id)
        if trigger_status.get("error"):
            errors.append("triggers")
    except RECOVERABLE_ERRORS:
        errors.append("triggers")
        logger.warning("employee trigger refresh failed pack=%s", pack_id, exc_info=True)

    status: dict[str, Any] = {}
    try:
        invalidate_workflow_tool_registry()
        status = build_employee_tools_status()
    except RECOVERABLE_ERRORS:
        errors.append("tools")
        logger.warning("employee tool refresh failed pack=%s", pack_id, exc_info=True)

    status["refreshed"] = not errors and all(row.status != "failed" for row in routes)
    status["routes_reloaded"] = [row.pack_id for row in routes if row.status == "ready"]
    status["route_results"] = [asdict(row) for row in routes]
    status["refresh_errors"] = errors
    status["triggers"] = trigger_status
    tool_count = int(status.get("registered_tool_count") or 0)
    logger.info(
        "employee runtime refreshed pack=%s registered_tools=%s",
        pack_id or "*",
        tool_count,
    )
    return status


def warm_employee_tool_registry() -> dict[str, Any]:
    """启动时预热已安装员工元数据；账号工具目录在请求时派生。"""
    from app.mod_sdk.employee_tool_registry import build_employee_tools_status

    status = build_employee_tools_status()
    try:
        from app.application.employee_runtime.triggers import refresh_employee_triggers

        status["triggers"] = refresh_employee_triggers()
    except RECOVERABLE_ERRORS:
        logger.debug("warm employee triggers skipped", exc_info=True)
    tool_count = int(status.get("registered_tool_count") or 0)
    logger.info(
        "employee package warm scan: %s installed tool definitions",
        tool_count,
    )
    return status


__all__ = ["refresh_employee_pack_runtime", "warm_employee_tool_registry"]
