"""员工能力声明只收窄当前账号的权威能力目录，不注册独立工具契约。"""

from __future__ import annotations

from functools import partial
from typing import Any

import xcagi_core

_capability_text = xcagi_core.employee_capability_text
_explicit_allowlist = xcagi_core.employee_explicit_tools


def bound_management_read(employee_id, data, direct):
    """Specialized approvals remain bound to the original SQL work order."""
    from app.application.admin_control.solution_reception import cooperation_action
    from app.application.employee_runtime.engineering_ticket import engineering_ticket_action
    from app.application.employee_runtime.security_clearance import clearance_action
    from app.application.super_employee.engineering_candidate import engineering_candidate_action

    return clearance_action(employee_id, data) or (
        direct.get("read_only") is True
        and any(check(employee_id, data) for check in (
            cooperation_action, engineering_ticket_action, engineering_candidate_action
        ))
    )


def read_schema(config: dict[str, Any]) -> dict[str, Any] | None:
    from app.application.employee_runtime.config_v2_adapter import _mapping

    actions = _mapping(config, "actions")
    direct = _mapping(actions, "direct_python")
    schema = _mapping(direct, "input_schema")
    if (
        actions.get("handlers") == ["direct_python"]
        and direct.get("implementation") == "employee_module"
        and direct.get("execution_mode") == "deterministic"
        and direct.get("read_only") is True
        and isinstance(direct.get("action"), str) and direct["action"].strip()
        and schema.get("type") == "object"
        and isinstance(schema.get("properties"), dict)
        and isinstance(schema.get("required"), list)
        and schema["required"]
        and all(isinstance(key, str) and key in schema["properties"] for key in schema["required"])
    ):
        return schema
    return None


def trusted_read_pack(employee_id, pack, context) -> bool:
    from app.application.employee_runtime.loader import (
        pack_has_direct_python_runtime,
        verify_direct_python_pack_trust,
    )

    path = pack.get("pack_dir")
    manifest = pack["manifest"]
    return bool(
        path and pack.get("pack_id") == manifest.get("id") == employee_id
        and manifest.get("artifact") == "employee_pack"
        and pack_has_direct_python_runtime(path)
        and verify_direct_python_pack_trust(path, context=context)[0]
    )


def read_request(employee_id, pack, config, context, payload, management_input, source_data):
    """Return validated fields, an empty goal, or None for the original handler."""
    from app.application.agent_orchestrator.tool_permission import actor_tool_denial
    from app.application.agent_orchestrator.tool_schema import validate_schema_object
    from app.domain.employee.invocation import employee_business_input
    from app.domain.shared_services import service_failure

    schema = read_schema(config)
    if (
        not schema or not context.get("_actor_authorization") or not context.get("run_id")
        or context.get("source") != "xiaox_runtime" or context.get("_employee_event_binding")
        or context.get("_development_contract")
    ):
        return None, None

    def reject(code, message):
        return None, service_failure(
            error_code=code, message=message, execution={"outcome": "not_executed", "committed": False}
        )

    if denied := actor_tool_denial("employee", "execute", context):
        return reject(denied["error_code"], denied["message"])
    if not trusted_read_pack(employee_id, pack, context):
        return reject("employee_pack_untrusted", "员工包未通过执行校验")
    data = dict(management_input or employee_business_input(payload))
    data.pop("user_message", None)
    data.pop("workspace_root", None)
    if "source" in schema["properties"] and not management_input:
        data.update(source_data)
    if data and (
        not data.keys() <= schema["properties"].keys()
        or not validate_schema_object(schema, data)[0]
    ):
        return reject("employee_input_invalid", "请按岗位输入契约补全业务数据")
    if "action" in data and data["action"] != config["actions"]["direct_python"]["action"]:
        return None, None
    return data, None


def is_read_only(manifest, config):
    return xcagi_core.employee_read_only(manifest, config) or read_schema(config) is not None


def _employee_scope(manifest, config, *, chat=False):
    scope = xcagi_core.employee_tool_scope(manifest, config, chat=chat)
    if read_schema(config):
        scope["read_only"] = True
    return scope


def __getattr__(name: str):
    if name not in ("WRITE_TOOLS", "CODE_WRITE_TOOLS"):
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from resources.config.risk_actions_loader import list_code_write_tools, list_write_tools

    return list_write_tools() if name == "WRITE_TOOLS" else list_code_write_tools()


def _resolve_employee_tools(
    chat: bool, /,
    employee_id: str,
    manifest: dict[str, Any],
    config: dict[str, Any],
    runtime_context: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Interactive chat accepts only explicit grants and always forces read-only."""
    scope = _employee_scope(manifest, config, chat=chat)
    if chat and not scope["allowed_tools"]:
        return []
    from app.application.tools.workflow import get_workflow_tool_registry

    return get_workflow_tool_registry(runtime_context, **scope)


resolve_employee_tools = partial(_resolve_employee_tools, False)
resolve_employee_chat_tools = partial(_resolve_employee_tools, True)


def catalog_action_names(registry, manifest, config) -> list[str]:
    from app.application.tools.registered_capabilities import scoped_registry

    visible = scoped_registry(registry, **_employee_scope(manifest, config))
    return sorted(f"{tool}.{action}" for tool, spec in visible.items() for action in spec["actions"])


def employee_tool_names(
    employee_id: str,
    manifest: dict[str, Any],
    config: dict[str, Any],
    runtime_context: dict[str, Any] | None = None,
) -> list[str]:
    from app.application.capability_catalog import workflow_registry

    return catalog_action_names(workflow_registry(dict(runtime_context or {})), manifest, config)


__all__ = [
    "employee_tool_names",
    "is_read_only",
    "resolve_employee_chat_tools",
    "resolve_employee_tools",
]


def platform_dispatch(employee_id: str, context: dict[str, Any]) -> bool:
    """A management role and the current platform binding are both required."""
    from app.application.admin_control.duty_dispatch import (
        management_dispatch_target,
        platform_employee_actor,
    )

    return management_dispatch_target(employee_id) and platform_employee_actor(context)


def store_skill(employee_ids: list[str]) -> str | None:
    from app.mod_sdk.duty_roster import is_retired_duty_employee_id

    for name in employee_ids:
        product = str(name or "").strip().lower().replace("_", "-")
        if product.startswith("store-") and is_retired_duty_employee_id(product.removeprefix("store-")):
            return product
    return None


def store_employee_denial(
    employee_ids: list[str], payload: dict[str, Any], context: dict[str, Any]
) -> dict[str, Any] | None:
    """The storefront edition of a management skill uses its own live entitlement."""
    store_id = store_skill(employee_ids)
    if store_id is None:
        return None
    if (
        str(payload.get("handler") or "").strip().lower() == "specialized"
        or "assignments" in payload
    ):
        return {
            "success": False,
            "error_code": "employee_host_admin_required",
            "error": "商店员工只执行本商品声明的技能",
        }

    from app.infrastructure.auth.agent_mod_scope import AgentModAuthorizationError, _bound_actor

    try:
        _bound_actor(context, required_mod_ids=(store_id,))
        active_mod = context["_actor_authorization"].get("mod_id")
        if active_mod and active_mod != store_id:
            raise AgentModAuthorizationError("任务绑定了其他商品")
    except AgentModAuthorizationError:
        return {
            "success": False,
            "error_code": "employee_store_entitlement_required",
            "error": "需要当前登录账号对该商店员工的有效授权",
        }
    return None


def host_employee_denial(
    employee_ids: list[str], payload: dict[str, Any], context: dict[str, Any]
) -> dict[str, Any] | None:
    """Customer execution grants do not grant host-side management tools."""
    if denial := store_employee_denial(employee_ids, payload, context):
        return denial
    if "_actor_authorization" not in context:
        return None
    from app.infrastructure.auth.agent_mod_scope import AgentModAuthorizationError, _bound_actor
    from app.mod_sdk.employee_specialized_tools_employee_map import EMPLOYEE_TOOLS

    try:
        actor = _bound_actor(context)
        from app.infrastructure.auth.agent_mod_scope import employee_admin

        if employee_admin(context, actor):
            return None
    except AgentModAuthorizationError:
        return {
            "success": False,
            "error_code": "tool_identity_required",
            "error": "员工身份授权无效",
        }
    from app.application.admin_control.cron_authority import scoped_occurrence

    if employee_ids and scoped_occurrence(employee_ids[0], context, payload=payload):
        return None
    if str(payload.get("handler") or "").strip() == "specialized" or any(
        EMPLOYEE_TOOLS.get(name) for name in employee_ids
    ):
        return {
            "success": False,
            "error_code": "employee_host_admin_required",
            "error": "宿主管理员工和专用工具需要平台管理员权限",
        }
    return None
