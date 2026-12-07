from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
MOD_DIR = REPO / "mods" / "bridge" / "xcagi-planner-bridge"


def test_planner_mod_manifest_tools_execution_flag():
    data = json.loads((MOD_DIR / "manifest.json").read_text(encoding="utf-8"))
    cfg = data.get("config") or {}
    assert cfg.get("planner_tools_execution") is True


def test_planner_tools_config_file():
    cfg = json.loads((MOD_DIR / "config" / "planner_tools.json").read_text(encoding="utf-8"))
    assert cfg.get("schema_version") == 1
    assert cfg["execution"]["delegate"] == "capability_contract"
    assert "mod_native_tools" not in cfg
    assert "host_delegated_tools" not in cfg


def test_planner_blueprints_tools_execute_route():
    text = (MOD_DIR / "backend" / "blueprints.py").read_text(encoding="utf-8")
    assert "/tools/execute" in text
    assert "from app.mod_sdk.planner_compat import run_planner_tool_agent" in text
    assert 'data.get("success")' in text


def test_list_planner_tools_registry_detail_host_path(monkeypatch):
    from app.mod_sdk import planner_native_tools as pnt
    from app.mod_sdk import planner_tools as pt

    monkeypatch.setattr(pt, "is_planner_tools_via_mod_enabled", lambda: False)
    monkeypatch.setattr(pnt, "is_planner_native_tools_enabled", lambda: False)
    data = pt.list_planner_tools_registry_detail()
    assert data.get("success") is True
    assert data.get("execution_path") == "host.workflow"
    assert isinstance(data.get("tool_names"), list)
    assert data["tool_names"] == []


def test_list_planner_tools_registry_detail_mod_facade(monkeypatch):
    from app.mod_sdk import planner_native_tools as pnt
    from app.mod_sdk import planner_tools as pt

    monkeypatch.setattr(pt, "is_planner_tools_via_mod_enabled", lambda: True)
    monkeypatch.setattr(pnt, "is_planner_native_tools_enabled", lambda: False)
    data = pt.list_planner_tools_registry_detail()
    assert data.get("execution_via_mod_facade") is True
    from tests.mod_sdk_expectations import MOD_FACADE_EXECUTION_PATHS

    assert data.get("execution_path") in MOD_FACADE_EXECUTION_PATHS
    assert "tools/execute" in str(data.get("tools_execute_endpoint") or "")


def test_resolve_planner_tool_executor_env(monkeypatch):
    from app.mod_sdk.planner_tools import (
        execute_planner_workflow_tool,
        resolve_planner_tool_executor,
    )

    monkeypatch.delenv("XCAGI_PLANNER_TOOLS_VIA_MOD", raising=False)
    monkeypatch.setattr(
        "app.mod_sdk.planner_tools.is_planner_tools_via_mod_enabled",
        lambda: False,
    )
    assert resolve_planner_tool_executor().__name__ == "execute_workflow_tool"

    monkeypatch.setenv("XCAGI_PLANNER_TOOLS_VIA_MOD", "1")
    monkeypatch.setattr(
        "app.mod_sdk.planner_tools.is_planner_tools_via_mod_enabled",
        lambda: True,
    )
    assert resolve_planner_tool_executor().__name__ == "execute_planner_workflow_tool"
    raw = execute_planner_workflow_tool("excel_chart_recommend", {})
    assert json.loads(raw)["error_code"] == "unknown_tool"
    assert json.loads(raw)["execution_status"] == "not_started"


@pytest.mark.parametrize(
    "raw", [None, "", " ", "0", "1", "TRUE", " yes ", "on", "false", "invalid"]
)
@pytest.mark.parametrize("forced", [None, "1"])
def test_planner_switches_share_deployment_authority(monkeypatch, raw, forced):
    from app.mod_sdk import planner_native_tools as pnt
    from app.mod_sdk import planner_tools as pt
    from app.utils.deployment import env_flag

    assert pt._truthy_env is pnt._truthy_env is env_flag
    for name, value in (
        ("XCAGI_DISABLE_PLANNER_MOD_TOOLS", raw),
        ("XCAGI_DISABLE_PLANNER_NATIVE_TOOLS", raw),
        ("XCAGI_PLANNER_TOOLS_VIA_MOD", forced),
        ("XCAGI_PLANNER_NATIVE_TOOLS", forced),
    ):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    calls = []
    monkeypatch.setattr(pt, "is_planner_mod_installed", lambda: calls.append("installed") or True)
    monkeypatch.setattr(
        pt, "_manifest_tools_execution_enabled", lambda: calls.append("manifest") or True
    )
    monkeypatch.setattr(pnt, "_discover_native_tool_mods", lambda: calls.append("discover") or [{}])

    disabled = raw in ("1", "TRUE", " yes ", "on")
    assert pt.is_planner_tools_via_mod_enabled() is (not disabled)
    assert pnt.is_planner_native_tools_enabled() is (not disabled)
    assert calls == ([] if disabled or forced else ["installed", "manifest", "discover"])
