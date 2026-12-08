"""Native and external capabilities share contracts without sharing discovery I/O."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

from app.application.agent_orchestrator import tool_spec
from app.application.tools.mcp import registry
from app.application.tools.registered_capabilities import resolve_registered_capability_call
from app.fastapi_routes.tools_execute import _resolve_tool_request
from app.infrastructure.mcp.client import McpToolInfo
from app.infrastructure.mcp.config import McpServerConfig


def test_native_specs_and_http_names_resolve_during_single_flight_refresh(monkeypatch):
    entered, finish = Event(), Event()
    calls = []
    configs = [McpServerConfig(name="customers", command="local", read_only_tools=("query",))]

    def list_tools(config):
        calls.append(config.name)
        entered.set()
        assert finish.wait(10)
        return [McpToolInfo("query", "remote query", {}, True)]

    monkeypatch.setattr(registry, "list_tools", list_tools)
    monkeypatch.setattr(registry, "load_server_configs", lambda: configs)
    registry.reset_mcp_cache_for_tests()
    tool_spec.invalidate_tool_specs_cache()
    try:
        with ThreadPoolExecutor(max_workers=5) as pool:
            refresh = pool.submit(tool_spec.build_tool_specs_v2)
            try:
                assert entered.wait(5)
                external = pool.submit(tool_spec.get_tool_action_spec, "mcp__customers", "query")
                native = pool.submit(tool_spec.get_tool_action_spec, "customers", "query")
                name = pool.submit(_resolve_tool_request, {"name": "customers_query"})
                call = pool.submit(
                    resolve_registered_capability_call,
                    {"tool_id": "customers", "action": "query", "params": {}},
                )
                assert call.result(5)["success"]
                assert native.result(5).tool_id == "customers"
                assert name.result(5) == ("customers", "query", {})
                assert not refresh.done() and not external.done()
            finally:
                finish.set()
            catalog = refresh.result(5)
            assert external.result(5) == catalog[("mcp__customers", "query")]
            assert calls == ["customers"]
        assert catalog[("customers", "query")] == native.result()
        assert catalog[("mcp__customers", "query")].description == "remote query"
        assert tool_spec.build_tool_specs_v2(include_mcp=False) == {
            key: spec for key, spec in catalog.items() if not key[0].startswith("mcp__")
        }
        configs.clear()
        assert tool_spec.get_tool_action_spec("mcp__customers", "query") is None
        assert not registry.call_mcp_tool("mcp__customers", "query")["success"]
        assert tool_spec.get_tool_action_spec("customers", "query") == native.result()
    finally:
        registry.reset_mcp_cache_for_tests()
        tool_spec.invalidate_tool_specs_cache()


def test_ttl_refresh_rejects_timed_out_provider_after_previous_success(monkeypatch):
    config = McpServerConfig(name="online", command="local", read_only_tools=("inspect",))
    now = [1000.0]
    discoveries = []

    def list_tools(_config):
        discoveries.append(now[0])
        if len(discoveries) > 1:
            raise TimeoutError("local fixture stopped responding")
        return [McpToolInfo("inspect", "external", {}, True)]

    monkeypatch.setattr(registry, "list_tools", list_tools)
    monkeypatch.setattr(registry, "load_server_configs", lambda: [config])
    monkeypatch.setattr(registry, "time", SimpleNamespace(time=lambda: now[0]))
    registry.reset_mcp_cache_for_tests()
    tool_spec.invalidate_tool_specs_cache()
    try:
        approved = tool_spec.get_tool_action_spec("mcp__online", "inspect")
        assert approved is not None and approved.read_only
        now[0] += registry._CACHE_TTL_SECONDS - 1
        assert tool_spec.get_tool_action_spec("mcp__online", "inspect") == approved
        assert len(discoveries) == 1
        now[0] += 2
        assert tool_spec.get_tool_action_spec("customers", "query").risk == "low"
        assert len(discoveries) == 1
        assert tool_spec.get_tool_action_spec("mcp__online", "inspect") is None
        assert not registry.call_mcp_tool("mcp__online", "inspect")["success"]
        assert len(discoveries) == 2
    finally:
        registry.reset_mcp_cache_for_tests()
        tool_spec.invalidate_tool_specs_cache()
