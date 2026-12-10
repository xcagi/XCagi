"""Product parsing coalesces cacheable misses without sharing caller-owned results."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event, Lock
from unittest.mock import Mock

import pytest

from app.domain.shared_services.ai_product_parser import AIProductParser
from app.infrastructure.cache.intent_cache import IntentCache


@pytest.fixture
def cache():
    rows = {}
    backend = Mock()
    backend.get.side_effect = rows.get
    backend.set.side_effect = lambda key, value, ttl: rows.update({key: value})
    backend.delete.side_effect = lambda key: rows.pop(key, None)
    return IntentCache(scope="product_parse", enabled=True, backend=backend)


def parse(cache, compute, *, text="9803 10 桶", mod="stock"):
    return cache.get_or_compute(
        text,
        compute,
        mod_id=mod,
        ttl=33,
        should_cache=AIProductParser._should_cache_ai_result,
    )


@pytest.mark.parametrize("workers", [2, 8, 16])
def test_same_cold_product_key_runs_once_and_rechecks_backend(cache, workers):
    start = Barrier(workers)
    first = Event()
    release = Event()
    calls = []

    def compute():
        calls.append(1)
        first.set()
        assert release.wait(8)
        return {"product_code": "9803", "confidence": 0.9}

    def read():
        start.wait(8)
        return parse(cache, compute)

    with ThreadPoolExecutor(workers) as pool:
        jobs = [pool.submit(read) for _ in range(workers)]
        assert first.wait(8)
        release.set()
        results = [job.result(8) for job in jobs]
    assert len(calls) == 1
    assert all(item["product_code"] == "9803" for item in results)
    assert len({id(item) for item in results}) == workers
    results[0]["product_code"] = "mutated"
    assert parse(cache, compute)["product_code"] == "9803"
    assert len(calls) == 1
    assert cache._backend.set.call_args.kwargs["ttl"] == 33
    cache.invalidate("9803 10 桶", "stock")
    parse(cache, compute)
    assert len(calls) == 2
    assert not cache._flights


def test_product_workers_do_not_wait_for_other_scopes_or_original_text(cache):
    ready = Barrier(3)

    def read(text, mod):
        def compute():
            ready.wait(8)
            return {"product_code": text + mod, "confidence": 0.8}

        return parse(cache, compute, text=text, mod=mod)["product_code"]

    with ThreadPoolExecutor(3) as pool:
        jobs = [pool.submit(read, *key) for key in [("A", "m"), ("a", "m"), ("a", "n")]]
        assert [job.result(9) for job in jobs] == ["Am", "am", "an"]
    assert not cache._flights


def test_product_failures_are_not_cacheable_and_release_waiters(cache):
    start = Barrier(4)
    calls = []
    mutex = Lock()

    def compute():
        with mutex:
            calls.append(1)
            if len(calls) == 1:
                raise ValueError("provider rejected input")
        return None

    def read():
        start.wait(8)
        try:
            return parse(cache, compute)
        except ValueError:
            return "rejected"

    with ThreadPoolExecutor(4) as pool:
        results = [job.result(9) for job in [pool.submit(read) for _ in range(4)]]
    assert len(calls) == 4
    assert results.count(None) == 3 and results.count("rejected") == 1
    assert not cache._flights
    cache._backend.set.assert_not_called()


def test_product_context_changes_never_reuse_another_result(cache):
    context = [7, "alice", "route1"]
    cache._product_context = lambda: tuple(context)
    calls = []

    def compute():
        calls.append(tuple(context))
        return {"product_code": str(len(calls)), "confidence": 0.9}

    assert parse(cache, compute)["product_code"] == "1"
    context[0] = 8
    assert parse(cache, compute)["product_code"] == "2"
    context[1] = "bob"
    assert parse(cache, compute)["product_code"] == "3"
    context[2] = "route2"
    assert parse(cache, compute)["product_code"] == "4"
    cache._product_context = Mock(side_effect=ValueError("unverified"))
    assert parse(cache, compute)["product_code"] == "5"
    assert cache._backend.set.call_count == 4


def test_unavailable_product_cache_never_retries_model_error(cache):
    cache._backend.get.side_effect = OSError("offline")
    compute = Mock(side_effect=ValueError("model"))
    with pytest.raises(ValueError, match="model"):
        parse(cache, compute)
    compute.assert_called_once()
    assert not cache._flights


def test_host_cache_scopes_by_tenant_model_actor_run_and_excludes_private_clients(monkeypatch):
    from types import SimpleNamespace

    from app.domain.context.current_request import tenant_scope
    from app.infrastructure.cache.intent_cache import product_cache_context
    from app.infrastructure.llm.client import llm_client_factory_scope
    from app.infrastructure.llm.model_admission import (
        model_billing_run_scope,
        model_rate_limit_scope,
    )
    from app.infrastructure.llm.providers import registry

    model = SimpleNamespace(provider_id="test", model="model-a")
    monkeypatch.setattr(registry, "get_active_provider", lambda **_: model)
    factory = Mock()
    with tenant_scope(7):
        with pytest.raises(ValueError, match="unscoped"):
            product_cache_context()
        with model_rate_limit_scope({"actor_id": "user", "tenant_id": 7}):
            identity = product_cache_context()
            with model_billing_run_scope("independent-run"):
                assert product_cache_context() != identity
            with tenant_scope(8):
                assert product_cache_context() != identity
            with llm_client_factory_scope(factory), pytest.raises(ValueError, match="private"):
                product_cache_context()
            factory.assert_not_called()
            model.model = "model-b"
            assert product_cache_context() != identity
