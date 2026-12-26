"""Project mounted Mod GET contracts through the existing workflow tool registry."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request
from fastapi.dependencies.utils import get_flat_params
from pydantic import TypeAdapter

from app.http.route_inventory import iter_effective_routes

# Existing releases predate ai_tools. These are audited JSON reads, never
# guessed from verbs or copied from a caller-provided URL.
_READS = {
    "attendance-industry": "departments schedules employees records",
    "xcagi-bi": "report orders",
    "xcagi-crm": "summary",
    "xcagi-crm-after-sales": "customers tickets",
    "xcagi-crm-sales-planning": "opportunities",
    "xcagi-fms": "dashboard receivables payables transactions",
    "xcagi-hrm": "summary departments employees",
    "xcagi-mes": "orders boms warehouses",
    "xcagi-oa": "flows requests",
    "xcagi-pms": "workspace",
    "xcagi-qms": "inspections",
    "xcagi-scm": "plan warehouses suppliers",
    "xcagi-tms": "waybills",
    "xcagi-wms": "sources tasks warehouses stock",
    "xcagi-long-recorder": "status",
}


_GRANTS = {
    "xcagi-bi": "tool.reports.sales_summary",
    "xcagi-crm": "customer.view",
    "xcagi-crm-after-sales": "customer.view",
    "xcagi-crm-sales-planning": "customer.view",
    "xcagi-tms": "shipment.view",
    "xcagi-wms": "shipment.view",
    "xcagi-fms": "tool.finance.ledger_query",
    "xcagi-mes": "mes.view",
    "xcagi-qms": "qms.view",
    "xcagi-scm": "scm.plan.view",
    "xcagi-pms": "project.view",
}


def _schema(route):
    properties, required = {}, []
    if route.dependant.body_params:
        return None
    for field in get_flat_params(route.dependant):
        if field.field_info.in_.value != "query" or field.alias in {
            "tenant_id",
            "user_id",
            "session_id",
            "owner_id",
            "mod_id",
        }:
            return None
        properties[field.alias] = TypeAdapter(field.field_info.rebuild_annotation()).json_schema()
        if field.field_info.is_required():
            required.append(field.alias)
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


def _reads(meta):
    mid = meta.id
    if meta.ai_tools is None:
        return {"query_" + name: name for name in _READS.get(mid, "").split()}
    tool = meta.ai_tools.get("mod__" + mid)
    actions = tool.get("actions") if isinstance(tool, dict) else None
    if not isinstance(actions, dict):
        return {}
    paths = {}
    for name, spec in actions.items():
        if not isinstance(spec, dict):
            continue
        path = spec.get("path")
        if (
            spec.get("read_only") is True
            and spec.get("risk") == "low"
            and spec.get("method") == "GET"
            and re.fullmatch(r"query_[a-z0-9_]+", name)
            and isinstance(path, str)
            and re.fullmatch(r"[a-z0-9_-]+(?:/[a-z0-9_-]+)*", path)
        ):
            paths.setdefault(name, path)
    return {k: v for k, v in paths.items() if list(paths.values()).count(v) == 1}


def mount_installed_queries(meta):
    """Mount on activation, before any page visit, leaving staged upgrades untouched."""
    from app.infrastructure.mods.manifest import ModMetadata
    from app.infrastructure.mods.mod_manager import ensure_mod_api_ready

    if not isinstance(meta, ModMetadata) or not _reads(meta):
        return True
    from app.infrastructure.mods.install_receipts import read_verified_install

    installed = read_verified_install(meta.id)
    return bool(installed and (installed["requires_restart"] or ensure_mod_api_ready(meta.id)))


def _mounted(only=None):
    from app.infrastructure.mods.management.paths import is_mods_disabled
    from app.infrastructure.mods.mod_manager import get_mod_manager

    if is_mods_disabled():
        return
    manager = get_mod_manager()
    for mid, bindings in tuple(manager._mounted_mod_routes.items()):
        if only and only != mid:
            continue
        meta = manager.get_mod(mid)
        if not meta or mid not in manager._http_routes_registered or len(bindings) != 1:
            continue
        app, routes = next(iter(bindings.items()))
        paths = _reads(meta)
        if not paths:
            continue
        live = {id(r) for r in app.router.routes}
        active = [r for r in routes if id(r) in live]
        reads = [r for r in iter_effective_routes(active) if "GET" in (r.methods or ())]
        for action, path in paths.items():
            matches = [r for r in reads if r.path == f"/api/mod/{mid}/{path}"]
            if (
                len(matches) == 1
                and matches[0].include_in_schema
                and hasattr(matches[0].original_route, "dependant")
            ):
                yield mid, meta, app, matches[0], action


def discover_mod_tool_declarations(only=None):
    result = {}
    for mid, meta, _, route, action in _mounted(only):
        schema = _schema(route.original_route)
        if schema is None:
            continue
        tool = result.setdefault(
            "mod__" + mid,
            {"mod_id": mid, "owner_mod_id": mid, "description": meta.name, "actions": {}},
        )
        tool["actions"][action] = {
            "risk": "low",
            "read_only": True,
            "idempotent": True,
            "input_schema": schema,
            "description": f"{meta.name} 查询 {action[6:]}",
            "version": meta.version,
        }
    return result


def merge_mod_tools(registry):
    return discover_mod_tool_declarations() | registry


def _request(context):
    from app.application.market_llm.authentication import authenticated_agent_session_id

    sid = authenticated_agent_session_id(context)
    actor = context["_actor_authorization"]
    if actor["execution_tenant_id"] != actor["tenant_id"]:
        raise PermissionError
    return Request(
        {"type": "http", "method": "GET", "path": "/", "headers": [(b"x-session-id", sid.encode())]}
    )


def authorize(request, mid):
    from app.infrastructure.mods.install_receipts import query_revision
    from app.infrastructure.mods.mod_manager import get_mod_manager
    from app.mod_sdk.runtime_frontend import authorized_install

    manager = get_mod_manager()
    meta = manager.get_mod(mid)
    path = meta.mod_path if meta else manager.resolve_mod_directory(mid)
    if not path:
        raise PermissionError
    root = Path(path).resolve()
    shipped = Path(__file__).resolve().parents[3] / "mods"
    if mid == "xcagi-erp-domain-bridge" and root == shipped / "bridge" / mid:
        return (mid, "bridge", "")
    if mid == "attendance-industry":
        from app.mod_sdk.industry_seed import open_industry_seed_mod_ids

        seed = shipped / "system" / mid
        if mid in open_industry_seed_mod_ids() and root == seed:
            return (mid, "seed", "")
    install, _, _ = authorized_install(request, mid)
    revision = (mid, install["package_sha256"], install["runtime_process_id"])
    if (
        install["runtime_status"] != "running"
        or str(root) != install["installed_root"]
        or (query_revision.get() and revision not in query_revision.get())
    ):
        raise PermissionError
    return revision


def capture_revision(step, context):
    from graphlib import TopologicalSorter

    from app.infrastructure.mods.manifest import is_host_dependency
    from app.infrastructure.mods.mod_manager import get_mod_manager

    mid = step.tool_id[5:]
    if not any(action == step.action for *_, action in _mounted(mid)):
        raise PermissionError
    graph = {}
    pending = [mid]
    while pending:
        key = pending.pop()
        meta = get_mod_manager().get_mod(key)
        if not meta:
            raise PermissionError
        graph[key] = [dep for dep in meta.dependencies if not is_host_dependency(dep)]
        pending.extend(dep for dep in graph[key] if dep not in graph)
    request = _request(context)
    return [authorize(request, key) for key in TopologicalSorter(graph).static_order()]


def restore_revision(snapshot, context):
    from fastapi import FastAPI

    from app.enterprise.mod_entitlements import restore_entitlements_from_session_row
    from app.infrastructure.mods.install_receipts import query_revision
    from app.infrastructure.mods.mod_auth import ModContextMiddleware
    from app.infrastructure.mods.mod_manager import (
        _register_single_mod_http_routes,
        get_mod_manager,
    )

    # Only called in the single-use spawned worker, never from tool parameters.
    *dependencies, revision = snapshot
    mid = revision[0]
    query_revision.set(tuple(tuple(item) for item in snapshot))
    request = _request(context)
    restore_entitlements_from_session_row(request.headers["x-session-id"])
    authorize(request, mid)
    app = FastAPI()
    app.add_middleware(ModContextMiddleware)
    manager = get_mod_manager()
    for dep in dependencies:
        if authorize(request, dep[0]) != tuple(dep) or not manager.load_mod(dep[0]):
            raise PermissionError
    if not _register_single_mod_http_routes(app, manager, mid) or authorize(request, mid) != tuple(
        revision
    ):
        raise PermissionError


def visible_actions(context, ids, actor, permissions):
    from app.application.tenant_rbac_policy import owner_permission_for_user
    from app.mod_sdk.owner_workspace import module_read_permissions

    if not ids:
        return set()
    try:
        request = _request(context)
    except (PermissionError, HTTPException):
        return set()
    visible = set()
    for mid in ids:
        try:
            authorize(request, mid)
            tool_id = "mod__" + mid
            grants = set(permissions or ())
            grant = _GRANTS.get(mid)
            if grant and permissions is not None and grant not in grants:
                scope = dict(request.scope, path=f"/api/mod/{mid}/")
                if grant not in module_read_permissions(
                    Request(scope), actor, grants, mid
                ) and not (mid == "xcagi-pms" and owner_permission_for_user(actor)):
                    continue
            if mid.startswith("xcagi-crm-"):
                authorize(request, "xcagi-crm")
            for action in ids[mid]:
                if permissions is not None:
                    if (
                        mid == "xcagi-bi"
                        and action == "query_orders"
                        and "tool.sales.query" not in grants
                    ):
                        continue
                    if (
                        mid == "xcagi-scm"
                        and action in {"query_warehouses", "query_suppliers"}
                        and not {"tool.purchase.create_order", "tool.purchase.query_orders"}
                        <= grants
                    ):
                        continue
                visible.add((tool_id, action))
        except (HTTPException, PermissionError, ValueError):
            continue
    return visible


async def execute_mod_query(tool_id, action, params, context):
    import httpx

    from app.application.agent_orchestrator.tool_permission import actor_tool_denial
    from app.application.agent_orchestrator.tool_spec import validate_tool_call

    checked = validate_tool_call(tool_id, action, params, require_exact_input=True)
    if not checked.ok:
        return {"success": False, "error_code": checked.error_code, "message": checked.message}
    denied = actor_tool_denial(tool_id, action, context, params)
    if denied:
        return denied
    for mid, _, app, route, name in _mounted(tool_id[5:]):
        if tool_id != "mod__" + mid or name != action:
            continue
        if (context.get("_mod_authorization") or {}).get("mod_id", mid) != mid:
            break
        try:
            request = _request(context)
            authorize(request, mid)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://localhost", trust_env=False
            ) as client:
                response = await client.get(route.path, params=params, headers=request.headers)
            if response.status_code == 200 and response.headers.get("content-type", "").startswith(
                "application/json"
            ):
                data = response.json()
                return (
                    data
                    if isinstance(data, dict) and "success" in data
                    else {"success": True, "data": data}
                )
            return {
                "success": False,
                "error_code": "mod_query_failed",
                "status": response.status_code,
            }
        except (PermissionError, HTTPException, ValueError):
            break
    return {
        "success": False,
        "error_code": "mod_unavailable",
        "message": "模块未加载或账号权限已变更",
    }


def mod_capability_cards(mod_id: str, runtime_context: dict[str, Any] | None = None):
    from app.application.agent_orchestrator.tool_spec import build_tool_specs_v2
    from app.application.capability_catalog import authorized_tool_specs

    tid = "mod__" + mod_id
    actions = [
        {
            "action": name,
            "risk": s.risk,
            "read_only": s.read_only,
            "idempotent": s.idempotent,
            "required_params": s.required_params,
            "description": s.description,
            "schema_digest": s.schema_digest,
        }
        for (tool, name), s in authorized_tool_specs(
            runtime_context or {}, specs=build_tool_specs_v2(tool_id=tid)
        ).items()
        if tool == tid
    ]
    tools = (
        [{"tool_id": tid, "description": actions[0]["description"], "actions": actions}]
        if actions
        else []
    )
    return {"mod_id": mod_id, "capability_count": len(actions), "tools": tools}
