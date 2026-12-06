"""
Task Context Service 测试
"""

import pytest

from app.domain.shared_services.task_context_service import get_task_context_service


class TestTaskContextService:
    """任务上下文服务测试"""

    @pytest.fixture
    def service(self):
        svc = get_task_context_service()
        svc.clear("test_user")
        yield svc
        svc.clear("test_user")

    def test_get_empty_context(self, service):
        result = service.get("nonexistent_user")
        assert result is None

    def test_set_and_get_context(self, service):
        task_data = {"task_type": "shipment_generate", "slots": {"unit_name": "测试单位"}}
        service.set("test_user", task_data)
        result = service.get("test_user")
        assert result is not None
        assert result["task_type"] == "shipment_generate"

    def test_delete_context(self, service):
        task_data = {"task_type": "test"}
        service.set("test_user", task_data)
        service.clear("test_user")
        assert service.get("test_user") is None

    def test_get_task_context_service_singleton(self):
        svc1 = get_task_context_service()
        svc2 = get_task_context_service()
        assert svc1 is svc2


def test_domain_facade_reuses_utility_implementation_and_retains_traces(monkeypatch):
    from app.domain.shared_services.task_context_service import (
        TaskContextService as DomainContext,
    )
    from app.neuro_bus import neuro_service_instrumentation as instrumentation
    from app.utils.async_task.task_context import TaskContextService as UtilityContext

    traces = []
    monkeypatch.setattr(instrumentation, "_svc_enter", lambda: True)
    monkeypatch.setattr(instrumentation, "_svc_exit", lambda: None)
    monkeypatch.setattr(
        instrumentation,
        "neuro_trace_service_call",
        lambda module, method, phase, **kwargs: traces.append((module, method, phase)),
    )
    assert issubclass(DomainContext, UtilityContext)
    assert DomainContext.__init__ is UtilityContext.__init__
    plain = UtilityContext()
    domain = DomainContext()

    for context in (plain, domain):
        assert context.get("user") is None
        context.set("user", {"task_type": "shipment"})
        assert context.get("user")["task_type"] == "shipment"
        context.set_last_customer("user", {"name": "example"})
        assert context.get_last_customer("user")["name"] == "example"
        context.clear("user")
        assert context.get("user") is None
        context.get_last_customer("user")["updated_at"] = 0
        assert context.cleanup(max_age_seconds=1) == 1
        assert context.get_last_customer("user") is None

    methods = [
        "get", "set", "get", "set_last_customer", "get_last_customer",
        "clear", "get", "get_last_customer", "cleanup", "get_last_customer",
    ]
    assert traces == [
        ("app.domain.shared_services.task_context_service", method, phase)
        for method in methods
        for phase in ("start", "end")
    ]
    plain.set("isolated", {"task_type": "legacy"})
    assert domain.get("isolated") is None
    assert callable(domain._publish_event)


def test_legacy_context_getters_retain_separate_instances():
    from app.utils.async_task.task_context import (
        get_task_context_service as get_utility_context,
    )

    assert get_task_context_service() is not get_utility_context()
