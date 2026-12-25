from __future__ import annotations

from app.domain.workflow_tool_action import (
    ACTION_ALIASES as ACTION_ALIASES,
)
from app.domain.workflow_tool_action import (
    CANONICAL_ACTIONS as CANONICAL_ACTIONS,
)
from app.domain.workflow_tool_action import (
    _normalize_action as _normalize_action,
)


def _validate_required_params(tool_id: str, action: str, params: dict | None) -> tuple[bool, str]:
    from app.domain.shipment.shipment_inputs import missing_shipment_call_fields

    payload = dict(params or {})
    missing = missing_shipment_call_fields(tool_id, action, payload)
    if missing:
        return False, "缺少有效出货参数：" + "、".join(missing)
    if (tool_id, action) == ("shipment_records", "create") and "purchase_unit" in payload:
        payload["unit_name"] = payload.get("unit_name") or payload["purchase_unit"]
    from app.application.agent_orchestrator.tool_spec import get_tool_action_spec

    spec = get_tool_action_spec(tool_id, action)
    required = spec.required_params if spec is not None else []
    if not required:
        return True, ""
    missing = [
        key
        for key in required
        if payload.get(key) is None
        or isinstance(payload.get(key), str)
        and not payload[key].strip()
        or isinstance(payload.get(key), list)
        and not payload[key]
    ]
    if missing:
        return False, f"缺少参数：{', '.join(missing)}"
    return True, ""


def get_workflow_tool_registry(
    runtime_context: dict | None = None, *, include_aiopen: bool = False
) -> dict:
    """Project the execution contracts; context-bearing discovery is account scoped."""
    from app.application.capability_catalog import workflow_registry

    return workflow_registry(runtime_context, include_aiopen=include_aiopen)
