"""Dynamic Mod -> AI Tool discovery and capability card projection (#3412).

Reuses ModManager, ToolActionSpecV2, and capability_catalog without creating a
parallel tool directory, executor, or permission system.
"""

from __future__ import annotations

import json
import logging
from copy import deepcopy
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_ALLOWED_RISKS = {"low", "medium", "high", "critical"}


def _normalized_mod_action(action_name: str, spec: Any) -> dict[str, Any] | None:
    name = str(action_name or "").strip()
    if not name or not isinstance(spec, dict):
        return None
    risk = str(spec.get("risk") or "low").strip().lower()
    if risk not in _ALLOWED_RISKS:
        return None
    input_schema = spec.get("input_schema")
    if input_schema is None:
        input_schema = {"type": "object", "properties": {}, "additionalProperties": False}
    if not isinstance(input_schema, dict) or input_schema.get("type") not in (None, "object"):
        return None
    required_params = spec.get("required_params")
    if required_params is None:
        required_params = list(input_schema.get("required") or [])
    if not isinstance(required_params, list):
        return None
    return {
        "risk": risk,
        "idempotent": spec.get("idempotent") is True,
        "read_only": spec.get("read_only") is True,
        "input_schema": deepcopy(input_schema),
        "required_params": [str(item) for item in required_params if str(item).strip()],
        "availability": "shared",
        "description": str(spec.get("description") or "").strip(),
    }


def _extract_manifest_ai_tools(manifest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    raw = manifest.get("ai_tools")
    if raw is None and isinstance(manifest.get("capabilities"), dict):
        raw = manifest["capabilities"].get("ai_tools")
    if not isinstance(raw, dict):
        return {}
    declared: dict[str, dict[str, Any]] = {}
    for tool_id, tool_meta in raw.items():
        tid = str(tool_id or "").strip()
        if not tid or not isinstance(tool_meta, dict):
            continue
        raw_actions = tool_meta.get("actions")
        if not isinstance(raw_actions, dict) or not raw_actions:
            continue
        actions: dict[str, dict[str, Any]] = {}
        for action_name, action_spec in raw_actions.items():
            normalized = _normalized_mod_action(action_name, action_spec)
            if normalized is not None:
                actions[str(action_name).strip()] = normalized
        if actions:
            declared[tid] = {
                "description": str(tool_meta.get("description") or "").strip(),
                "actions": actions,
            }
    return declared


def discover_mod_tool_declarations() -> dict[str, dict[str, Any]]:
    """Return declared AI tools for currently active, installed, non-disabled mods."""
    from app.infrastructure.mods.mod_manager import get_mod_manager

    manager = get_mod_manager()
    if manager is None or not hasattr(manager, "list_mods"):
        return {}
    try:
        mods = manager.list_mods() or []
    except Exception:
        logger.debug("discover_mod_tool_declarations: list_mods failed", exc_info=True)
        return {}

    discovered: dict[str, dict[str, Any]] = {}
    duplicate_ids: set[str] = set()
    for mod in mods:
        if not isinstance(mod, dict):
            continue
        if mod.get("disabled") is True or mod.get("active") is False:
            continue
        status = str(mod.get("status") or "active").strip().lower()
        if status in {"disabled", "inactive", "unloaded", "revoked", "error"}:
            continue
        mod_id = str(mod.get("id") or "").strip()
        manifest: dict[str, Any] = {}
        if isinstance(mod.get("manifest"), dict):
            manifest = mod["manifest"]
        else:
            raw_path = mod.get("path") or mod.get("manifest_path")
            if raw_path:
                candidate = Path(str(raw_path))
                if candidate.is_dir():
                    candidate = candidate / "manifest.json"
                if candidate.is_file():
                    try:
                        manifest = json.loads(candidate.read_text(encoding="utf-8"))
                    except (OSError, json.JSONDecodeError):
                        continue
        for tid, tool_meta in _extract_manifest_ai_tools(manifest).items():
            if tid in discovered or tid in duplicate_ids:
                duplicate_ids.add(tid)
                discovered.pop(tid, None)
                continue
            discovered[tid] = {**tool_meta, "mod_id": mod_id}
    return discovered


def merge_mod_tools(registry: dict[str, Any]) -> dict[str, Any]:
    """Merge active mod-declared AI tools into registry without overwriting existing tools."""
    merged = deepcopy(registry)
    for tool_id, tool_meta in discover_mod_tool_declarations().items():
        if tool_id in merged:
            # Never let an external/mod declaration shadow or hijack a built-in tool.
            continue
        merged[tool_id] = tool_meta
    return merged


def mod_capability_cards(
    mod_id: str,
    runtime_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Project read-only capability cards for a mod from the authorized tool catalog."""
    from app.application.capability_catalog import authorized_tool_specs

    target_mod = str(mod_id or "").strip()
    declarations = discover_mod_tool_declarations()
    mod_tool_ids = {
        tid for tid, meta in declarations.items() if str(meta.get("mod_id") or "") == target_mod
    }
    if not mod_tool_ids:
        return {"mod_id": target_mod, "capability_count": 0, "tools": []}

    specs = authorized_tool_specs(dict(runtime_context or {}), include_aiopen=False)
    grouped: dict[str, list[dict[str, Any]]] = {}
    for (tool_id, action), spec in sorted(specs.items()):
        if tool_id not in mod_tool_ids:
            continue
        grouped.setdefault(tool_id, []).append(
            {
                "action": action,
                "risk": spec.risk,
                "read_only": spec.read_only,
                "idempotent": spec.idempotent,
                "required_params": list(spec.required_params),
                "description": spec.description,
                "schema_digest": spec.schema_digest,
            }
        )
    tools = [
        {
            "tool_id": tid,
            "description": str(declarations[tid].get("description") or ""),
            "actions": actions,
        }
        for tid, actions in sorted(grouped.items())
    ]
    return {
        "mod_id": target_mod,
        "capability_count": sum(len(item["actions"]) for item in tools),
        "tools": tools,
    }
