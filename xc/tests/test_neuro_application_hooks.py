"""Application 桥接轻量单测（mock 发布，不依赖总线队列）。"""

import asyncio
from unittest.mock import patch

import pytest


def test_neuro_trace_app_service_call_invokes_publish(monkeypatch):
    monkeypatch.setenv("XCAGI_NEURO_INTENT", "1")
    with patch("app.neuro_bus.application_neuro_bridge._publish", return_value=True) as pub:
        from app.neuro_bus.application_neuro_bridge import neuro_trace_app_service_call

        neuro_trace_app_service_call("ShipmentApplicationService", "create_order", "start")
        assert pub.call_count == 1
        args, kwargs = pub.call_args
        assert args[0] == "application.service.trace"
        assert args[2] == "order"


def test_bump_domain_handler_metric_respects_flag(monkeypatch):
    from app.neuro_bus.neuro_trace_config import (
        bump_domain_handler_metric,
        clear_domain_handler_metrics,
        get_domain_handler_metrics,
    )

    clear_domain_handler_metrics()
    monkeypatch.setenv("XCAGI_NEURO_DOMAIN_METRICS", "0")
    bump_domain_handler_metric("unit.test.event")
    assert get_domain_handler_metrics() == {}

    monkeypatch.setenv("XCAGI_NEURO_DOMAIN_METRICS", "1")
    bump_domain_handler_metric("unit.test.event")
    assert get_domain_handler_metrics().get("unit.test.event") == 1

def _instrument_for_test(layer, cls, monkeypatch, observed):
    from app.neuro_bus import neuro_application_instrumentation, neuro_service_instrumentation

    if layer == "application":
        monkeypatch.setattr(
            neuro_application_instrumentation, "neuro_trace_app_service_call", observed
        )
        return neuro_application_instrumentation.instrument_application_service_class(cls)
    monkeypatch.setattr(neuro_service_instrumentation, "neuro_trace_service_call", observed)
    return neuro_service_instrumentation.instrument_service_layer_class(cls, "test.service")


@pytest.mark.parametrize("layer", ["application", "service"])
def test_parallel_observations_do_not_share_sampling(layer, monkeypatch):
    from app.neuro_bus import neuro_trace_config

    decisions = iter((False, True, True))
    monkeypatch.setattr(neuro_trace_config, "should_sample_app_service", lambda: next(decisions))
    observed = []

    async def run():
        entered = [asyncio.Event(), asyncio.Event()]
        resume = [asyncio.Event(), asyncio.Event()]

        class Worker:
            async def work(self, number):
                entered[number].set()
                await resume[number].wait()
                return number

            async def immediate(self):
                return 2

        worker = _instrument_for_test(
            layer, Worker, monkeypatch,
            lambda label, method, phase, **kwargs: observed.append((method, phase, kwargs)),
        )()
        first = asyncio.create_task(worker.work(0))
        await entered[0].wait()
        second = asyncio.create_task(worker.work(1))
        await entered[1].wait()
        resume[0].set()
        assert await first == 0
        resume[1].set()
        assert await second == 1
        assert await worker.immediate() == 2

    asyncio.run(run())
    assert [(method, phase) for method, phase, _ in observed] == [
        ("work", "start"), ("work", "end"), ("immediate", "start"), ("immediate", "end")
    ]
    ids = [kwargs["extra"]["observation_id"] for _, _, kwargs in observed]
    assert ids[0] == ids[1] and ids[2] == ids[3] and ids[0] != ids[2]


@pytest.mark.parametrize("layer", ["application", "service"])
def test_nested_and_failed_observations_keep_separate_call_identity(layer, monkeypatch):
    from app.neuro_bus import neuro_trace_config

    decisions = iter((True, False))
    monkeypatch.setattr(neuro_trace_config, "should_sample_app_service", lambda: next(decisions))
    observed = []
    original = ValueError("original")

    class Worker:
        def outer(self):
            return self.inner()

        def inner(self):
            raise original

        def next_call(self):
            return 7

    worker = _instrument_for_test(
        layer, Worker, monkeypatch,
        lambda label, method, phase, **kwargs: observed.append((method, phase, kwargs)),
    )()
    with pytest.raises(ValueError) as exc:
        worker.outer()
    assert exc.value is original
    assert worker.next_call() == 7
    assert [(method, phase) for method, phase, _ in observed] == [
        ("outer", "start"), ("inner", "start"), ("inner", "error"), ("outer", "error")
    ]
    ids = [kwargs["extra"]["observation_id"] for _, _, kwargs in observed]
    assert ids[0] == ids[3] and ids[1] == ids[2] and ids[0] != ids[1]
