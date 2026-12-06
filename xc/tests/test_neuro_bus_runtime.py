from __future__ import annotations

import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
MOD_DIR = REPO / "mods" / "bridge" / "xcagi-neuro-bus-bridge"


def test_neuro_bus_manifest_runtime_phase():
    data = json.loads((MOD_DIR / "manifest.json").read_text(encoding="utf-8"))
    cfg = data.get("config") or {}
    assert cfg.get("neuro_bus_facade") is True
    assert cfg.get("phase") == "S"
    assert (MOD_DIR / "backend" / "bus_runtime_factory.py").is_file()
    assert (MOD_DIR / "backend" / "bus_runtime_adapters.py").is_file()
    assert (MOD_DIR / "backend" / "bus_runtime_providers.py").is_file()


def test_create_bus_runtime_bundle():
    from app.infrastructure.mods.mod_manager import import_mod_backend_py

    mod = import_mod_backend_py(str(MOD_DIR), "xcagi-neuro-bus-bridge", "bus_runtime_factory")
    bundle = mod.create_bus_runtime_bundle()
    assert bundle.get("phase") == "S"
    assert bundle.get("provider_id") == "mod:xcagi-neuro-bus-bridge"
    for key in ("setup", "teardown", "publish", "health"):
        assert callable(bundle[key])


def test_list_neuro_bus_facade_registry_runtime_path(monkeypatch):
    from app.mod_sdk import neuro_bus_compat as compat

    monkeypatch.setattr(compat, "is_neuro_bus_via_mod_enabled", lambda: True)
    data = compat.list_neuro_bus_facade_registry()
    assert data.get("execution_path") == "mod_bus_runtime"
    assert data.get("phase") == "S"


def test_publish_neuro_event_runtime_host_path(monkeypatch):
    from app.mod_sdk import neuro_bus_runtime as rt

    monkeypatch.setattr(rt, "is_neuro_bus_runtime_via_mod_enabled", lambda: False)

    class _Bus:
        is_running = False

    monkeypatch.setattr("app.neuro_bus.bus.get_neuro_bus", lambda: _Bus())
    assert rt.publish_neuro_event_runtime("test.evt", {"x": 1}) is False


def test_run_lifespan_setup_host_path(monkeypatch):
    from app.mod_sdk import neuro_bus_runtime as rt

    monkeypatch.setattr(rt, "is_neuro_bus_runtime_via_mod_enabled", lambda: False)
    calls: list[str] = []

    async def _setup():
        calls.append("setup")

    class _Registry:
        async def initialize_all(self):
            calls.append("domains")

    monkeypatch.setattr("app.neuro_bus.bus_setup.setup_neuro_bus", _setup)
    monkeypatch.setattr(
        "app.neuro_bus.domains.domains_base.get_domain_registry",
        lambda: _Registry(),
    )

    import asyncio

    asyncio.run(rt.run_lifespan_setup())
    assert calls == ["setup", "domains"]


def test_get_neuro_bus_health_runtime_no_recursion(monkeypatch):
    from app.mod_sdk import neuro_bus_runtime as rt

    monkeypatch.setattr(rt, "is_neuro_bus_runtime_via_mod_enabled", lambda: False)

    class _Mgr:
        def get_health(self):
            return {"status": "ok", "source": "host_manager"}

    monkeypatch.setattr("app.neuro_bus.bus_setup.get_neuro_bus_manager", lambda: _Mgr())
    health = rt.get_neuro_bus_health_runtime()
    assert health.get("source") == "host_manager"


def test_host_and_mod_share_same_publish_implementation(monkeypatch):
    from app.infrastructure.mods.mod_manager import import_mod_backend_py
    from app.mod_sdk import neuro_bus_runtime as rt

    mod = import_mod_backend_py(str(MOD_DIR), "xcagi-neuro-bus-bridge", "bus_runtime_adapters")
    adapter = mod.ModNeuroBusRuntimeAdapter()

    class Bus:
        is_running = True

        def __init__(self):
            self.events = []

        def publish(self, event):
            self.events.append(event)
            return True

    bus = Bus()
    monkeypatch.setattr("app.neuro_bus.bus.get_neuro_bus", lambda: bus)
    monkeypatch.setattr(rt, "is_neuro_bus_runtime_via_mod_enabled", lambda: False)
    assert rt.publish_neuro_event_runtime("test.evt", {"x": 1}, "test")
    assert adapter.publish("test.evt", {"x": 1}, "test")
    assert len(bus.events) == 2
    for event in bus.events:
        assert event.metadata.correlation_id == event.metadata.event_id
        assert event.metadata.domain == "test"
    assert bus.events[0].metadata.event_id != bus.events[1].metadata.event_id
    bus.is_running = False
    assert not rt.publish_neuro_event_runtime("test.evt", {"x": 1}, "test")
    assert not adapter.publish("test.evt", {"x": 1}, "test")
    assert len(bus.events) == 2


@pytest.mark.parametrize("via_mod", [False, True])
def test_chat_turn_correlation_uses_original_scope_and_reports_actual_outcome(monkeypatch, via_mod):
    from app.infrastructure.mods.mod_manager import import_mod_backend_py
    from app.mod_sdk import neuro_bus_runtime as rt
    from app.neuro_bus import application_neuro_bridge as bridge

    mod = import_mod_backend_py(str(MOD_DIR), "xcagi-neuro-bus-bridge", "bus_runtime_factory")
    bundle = mod.create_bus_runtime_bundle()

    class Bus:
        is_running = True

        def __init__(self):
            self.events = []

        def publish(self, event):
            self.events.append(event)
            return True

    bus = Bus()
    monkeypatch.setattr("app.neuro_bus.bus.get_neuro_bus", lambda: bus)
    monkeypatch.setattr(rt, "is_neuro_bus_runtime_via_mod_enabled", lambda: via_mod)
    monkeypatch.setattr(rt, "_get_bundle", lambda: bundle)
    monkeypatch.setattr(bridge, "_stack_on", lambda: True)
    context = {
        "tenant_id": 7,
        "local_user_id": 3,
        "conversation_id": "session",
        "turn_id": "turn",
        "task_id": "original-task",
    }
    bridge.neuro_notify_chat_received("user", "same", None, context)
    bridge.neuro_notify_chat_received("user", "same", None, {**context, "tenant_id": 8})
    bridge.neuro_notify_chat_received("user", "same", None, {**context, "turn_id": "other"})
    bridge.neuro_notify_chat_completed(
        "user",
        "same",
        {
            "success": False,
            "run_id": "original-run",
            "history_persistence": {"status": "failed"},
        },
        dict(context),
        "waiting_approval",
    )
    received, other_tenant, other_turn, returned = bus.events
    assert received.metadata.correlation_id == returned.metadata.correlation_id
    assert received.metadata.correlation_id == received.payload["request_id"]
    assert len({received.metadata.event_id, returned.metadata.event_id}) == 2
    assert len({
        received.metadata.correlation_id,
        other_tenant.metadata.correlation_id,
        other_turn.metadata.correlation_id,
    }) == 3
    assert returned.payload["task_id"] == "original-task"
    assert returned.payload["run_id"] == "original-run"
    assert returned.payload["execution_state"] == "waiting_approval"
    assert returned.payload["history_status"] == "failed"
    assert returned.payload["success"] is False

    # Legacy unscoped observations must not manufacture a shared turn identity.
    bridge.neuro_notify_chat_received("user", "same")
    assert bus.events[-1].metadata.correlation_id == bus.events[-1].metadata.event_id
    assert "request_id" not in bus.events[-1].payload
    rt.publish_neuro_event_runtime(
        "unrelated.event", {"request_id": received.payload["request_id"]}, "ai_service"
    )
    assert bus.events[-1].metadata.correlation_id == bus.events[-1].metadata.event_id
