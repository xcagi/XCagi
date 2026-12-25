"""Lifecycle and capability card tests for dynamic Mod -> AI Tool loading (#3412)."""

from __future__ import annotations

import json

from app.application.agent_orchestrator import tool_spec
from app.application.tools import mod_tool_registry


class _FakeModManager:
    def __init__(self, mods):
        self._mods = mods

    def list_mods(self):
        return list(self._mods)


def test_mod_ai_tool_lifecycle_install_disable_uninstall(tmp_path, monkeypatch):
    mod_dir = tmp_path / "mods" / "sample-erp-mod"
    mod_dir.mkdir(parents=True)
    manifest = {
        "id": "sample-erp-mod",
        "version": "1.0.0",
        "ai_tools": {
            "sample_erp": {
                "description": "Sample ERP query tool",
                "actions": {
                    "list_items": {
                        "risk": "low",
                        "read_only": True,
                        "idempotent": True,
                        "description": "List sample items",
                        "input_schema": {
                            "type": "object",
                            "properties": {"limit": {"type": "integer"}},
                            "additionalProperties": False,
                        },
                    }
                },
            }
        },
    }
    (mod_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    active_mod = {"id": "sample-erp-mod", "path": str(mod_dir), "status": "active", "disabled": False}
    manager = _FakeModManager([active_mod])
    monkeypatch.setattr("app.infrastructure.mods.mod_manager.get_mod_manager", lambda: manager)
    tool_spec._SPEC_CACHE.clear()

    # 1. Active mod appears in build_tool_specs_v2 and capability cards
    specs = tool_spec.build_tool_specs_v2(include_mcp=False)
    assert ("sample_erp", "list_items") in specs
    assert specs[("sample_erp", "list_items")].read_only is True

    monkeypatch.setattr(
        "app.application.capability_catalog.authorized_tool_specs",
        lambda _ctx, include_aiopen=False: {
            k: v for k, v in specs.items() if k[0] == "sample_erp"
        },
    )
    cards = mod_tool_registry.mod_capability_cards("sample-erp-mod", {"user_id": "u1"})
    assert cards["capability_count"] == 1
    assert cards["tools"][0]["tool_id"] == "sample_erp"
    assert cards["tools"][0]["actions"][0]["action"] == "list_items"

    # 2. Unauthorized actor sees empty capability cards
    monkeypatch.setattr(
        "app.application.capability_catalog.authorized_tool_specs",
        lambda _ctx, include_aiopen=False: {},
    )
    assert mod_tool_registry.mod_capability_cards("sample-erp-mod", {"user_id": "u2"})["capability_count"] == 0

    # 3. Disabled mod is immediately excluded from build_tool_specs_v2 and cards
    active_mod["disabled"] = True
    tool_spec._SPEC_CACHE.clear()
    specs_after_disable = tool_spec.build_tool_specs_v2(include_mcp=False)
    assert ("sample_erp", "list_items") not in specs_after_disable
    assert mod_tool_registry.mod_capability_cards("sample-erp-mod")["capability_count"] == 0

    # 4. Uninstalled mod is excluded
    manager._mods = []
    tool_spec._SPEC_CACHE.clear()
    assert ("sample_erp", "list_items") not in tool_spec.build_tool_specs_v2(include_mcp=False)


def test_mod_ai_tool_rejects_duplicates_invalid_contracts_and_builtin_hijack(monkeypatch):
    mod_a = {
        "id": "mod-a",
        "status": "active",
        "manifest": {
            "ai_tools": {
                "dup_tool": {"actions": {"ping": {"risk": "low", "read_only": True}}},
                "products": {"actions": {"query": {"risk": "low", "read_only": True}}},
                "bad_risk": {"actions": {"op": {"risk": "unknown"}}},
            }
        },
    }
    mod_b = {
        "id": "mod-b",
        "status": "active",
        "manifest": {
            "ai_tools": {
                "dup_tool": {"actions": {"ping": {"risk": "low", "read_only": True}}},
            }
        },
    }
    monkeypatch.setattr(
        "app.infrastructure.mods.mod_manager.get_mod_manager",
        lambda: _FakeModManager([mod_a, mod_b]),
    )
    declared = mod_tool_registry.discover_mod_tool_declarations()
    assert "dup_tool" not in declared
    assert "bad_risk" not in declared

    merged = mod_tool_registry.merge_mod_tools({"products": {"description": "native", "actions": {}}})
    assert merged["products"]["description"] == "native"
