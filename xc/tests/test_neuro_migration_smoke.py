"""Neuro 迁移栈：路由 + Domain 注册 + Application 桥接冒烟（不依赖真实 LLM）。"""

import pytest


@pytest.fixture(autouse=True)
def _neuro_stack_on(monkeypatch):
    monkeypatch.setenv("XCAGI_NEURO_INTENT", "1")


def test_migration_smoke_route(client):
    r = client.get("/api/neuro/migration-smoke")
    assert r.status_code == 200
    data = r.json()
    assert "registered_domain_count" in data
    assert data.get("neuro_stack_enabled") is True
    assert data["reflex_greeting_hit"] is True


def test_migration_smoke_does_not_publish_intent_or_mutate_live_cache(client, monkeypatch):
    from app.domain.neuro.reflex_arc import get_reflex_arc
    from app.neuro_bus.integrations import intent_integration

    def unexpected_domain():
        pytest.fail("diagnostic probe must not publish business intent events")

    monkeypatch.setattr(intent_integration, "get_intent_domain", unexpected_domain)
    live = get_reflex_arc()
    before = live.get_stats()
    response = client.get("/api/neuro/migration-smoke")
    assert response.status_code == 200
    assert response.json()["reflex_greeting_hit"] is True
    assert live.get_stats() == before


def test_migration_smoke_does_not_probe_when_disabled(client, monkeypatch):
    monkeypatch.setenv("XCAGI_NEURO_INTENT", "0")
    response = client.get("/api/neuro/migration-smoke")
    assert response.status_code == 200
    assert response.json()["reflex_greeting_hit"] is False


def test_health_includes_neuro(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert "neuro" in body


def test_neurobus_health_route(client):
    r = client.get("/api/neurobus/health")
    assert r.status_code == 200
    assert isinstance(r.json(), dict)


def test_http_trace_increments_bus_published(client, monkeypatch):
    """XCAGI_NEURO_HTTP_TRACE=1 且采样 1.0 时，单次请求至少发布 started + completed。"""
    monkeypatch.setenv("XCAGI_NEURO_HTTP_TRACE", "1")
    monkeypatch.setenv("XCAGI_NEURO_HTTP_SAMPLE", "1.0")
    from app.neuro_bus.neuro_trace_config import clear_neuro_trace_config_cache

    clear_neuro_trace_config_cache()

    from app.neuro_bus.bus import get_neuro_bus

    bus = get_neuro_bus()
    if not bus.is_running:
        pytest.skip("NeuroBus not running in this app instance (no lifespan)")

    before = int(bus.get_stats().get("published", 0))
    r = client.get("/api/health")
    assert r.status_code == 200
    after = int(bus.get_stats().get("published", 0))
    assert after >= before + 2


def test_http_trace_skipped_when_neuro_stack_off(client, monkeypatch):
    """总线关闭时 HTTP 中间件不发布事件。"""
    monkeypatch.setenv("XCAGI_NEURO_INTENT", "0")
    monkeypatch.setenv("XCAGI_NEURO_HTTP_TRACE", "1")
    monkeypatch.setenv("XCAGI_NEURO_HTTP_SAMPLE", "1.0")
    from app.neuro_bus.neuro_trace_config import clear_neuro_trace_config_cache

    clear_neuro_trace_config_cache()

    from app.neuro_bus.bus import get_neuro_bus

    bus = get_neuro_bus()
    before = int(bus.get_stats().get("published", 0)) if bus.is_running else 0
    assert client.get("/api/health").status_code == 200
    after = int(bus.get_stats().get("published", 0)) if bus.is_running else 0
    assert after == before
