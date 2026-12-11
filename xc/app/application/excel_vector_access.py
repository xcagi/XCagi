"""Revalidate Excel ownership through the original live actor and tool policy."""

from typing import Any

from app.domain.excel.vector_scope import ExcelVectorOwner


def excel_vector_owner(
    runtime_context: dict[str, Any] | None, action: str, params: dict[str, Any]
) -> ExcelVectorOwner:
    from app.application.agent_orchestrator.tool_permission import actor_tool_denial
    from app.infrastructure.auth.agent_mod_scope import (
        AgentModAuthorizationError,
        agent_dataset_access_context,
    )

    context = dict(runtime_context or {})
    if not isinstance(context.get("_actor_authorization"), dict):
        raise PermissionError("Excel index access requires the original authenticated session")
    if actor_tool_denial("excel_vector_index", action, context, params) is not None:
        raise PermissionError("Excel index access is no longer authorized")
    try:
        access = agent_dataset_access_context(context)
    except AgentModAuthorizationError as exc:
        raise PermissionError("Excel index access is no longer authorized") from exc
    return ExcelVectorOwner(access.tenant_id, access.actor_id, access.mod_id)


def excel_vector_denied() -> dict[str, Any]:
    return {
        "success": False,
        "error_code": "excel_index_access_denied",
        "http_status_code": 403,
        "message": "当前登录身份或索引归属未获确认，请重新登录或核验原索引归属",
    }
