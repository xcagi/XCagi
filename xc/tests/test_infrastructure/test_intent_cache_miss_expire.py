"""Tests for app.infrastructure.cache.intent_cache — coverage ramp C3.3-b.

Covers:
* ``_normalize_text`` whitespace + case folding.
* ``_digest`` 16 hex char output.
* ``IntentCache.get_or_compute`` miss / hit / backend failure.
"""

from __future__ import annotations

from unittest.mock import MagicMock

from app.infrastructure.cache.intent_cache import (
    IntentCache,
    _digest,
    _normalize_text,
)


class TestNormalize:
    def test_lowercases_and_folds_whitespace(self) -> None:
        assert _normalize_text("  Hello   World  ") == "hello world"

    def test_empty_returns_empty(self) -> None:
        assert _normalize_text("") == ""
        assert _normalize_text(None) == ""  # type: ignore[arg-type]

    def test_punctuation_preserved(self) -> None:
        assert _normalize_text("Hi?") == "hi?"


class TestDigest:
    def test_returns_16_hex_chars(self) -> None:
        d = _digest("hello world")
        assert len(d) == 16
        assert all(c in "0123456789abcdef" for c in d)

    def test_same_input_same_digest(self) -> None:
        assert _digest("foo") == _digest("foo")

    def test_different_input_different_digest(self) -> None:
        assert _digest("foo") != _digest("bar")


class TestIntentCache:
    def test_disabled_cache_always_computes(self) -> None:
        cache = IntentCache(backend=None, enabled=False)
        compute = MagicMock(return_value={"intent": "shipment.create"})
        out = cache.get_or_compute(text="hi", mod_id="m1", compute_fn=compute)
        assert out == {"intent": "shipment.create"}
        compute.assert_called_once()

    def test_get_or_compute_with_backend_hit(self) -> None:
        backend = MagicMock()
        backend.get.return_value = {"intent": "cached"}
        cache = IntentCache(backend=backend, enabled=True, default_ttl=60)
        out = cache.get_or_compute(text="hi", mod_id="m1", compute_fn=lambda: {"intent": "fresh"})
        assert out == {"intent": "cached"}
        backend.get.assert_called_once()

    def test_get_or_compute_with_backend_miss_stores(self) -> None:
        backend = MagicMock()
        backend.get.return_value = None
        cache = IntentCache(backend=backend, enabled=True, default_ttl=60)
        # 默认 should_cache 不回填零/缺失置信度的结果（视为低质量）；带正置信度才会回填。
        compute = MagicMock(return_value={"intent": "fresh", "confidence": 0.9})
        out = cache.get_or_compute(text="hi", mod_id="m1", compute_fn=compute)
        assert out == {"intent": "fresh", "confidence": 0.9}
        backend.set.assert_called_once()

    def test_backend_failure_falls_through_to_compute(self) -> None:
        backend = MagicMock()
        backend.get.side_effect = ConnectionError("redis down")
        cache = IntentCache(backend=backend, enabled=True)
        compute = MagicMock(return_value={"intent": "computed"})
        out = cache.get_or_compute(text="hi", mod_id="m1", compute_fn=compute)
        assert out == {"intent": "computed"}
        compute.assert_called_once()


def test_product_wait_respects_shorter_invocation_deadline():
    import time

    from app.application.tool_execution_deadline import invocation_deadline
    from app.utils.performance.redis_cache import RedisCache

    cache = IntentCache(scope="product_parse", backend=RedisCache(), enabled=True)
    compute = MagicMock(return_value=1)
    lock = MagicMock()
    lock.acquire.return_value = False
    cache._product_locks[cache.make_key("sku", "mod-a")] = lock
    with invocation_deadline(time.monotonic() + 0.25):
        assert cache.get_or_compute("sku", compute, "mod-a") is None
    assert 0 < lock.acquire.call_args.kwargs["timeout"] <= 0.25
    lock.release.assert_not_called()
    compute.assert_not_called()


def test_product_invocation_expired_during_wait_does_not_dispatch():
    import time

    from app.application.tool_execution_deadline import invocation_deadline
    from app.utils.performance.redis_cache import RedisCache

    cache = IntentCache(scope="product_parse", backend=RedisCache(), enabled=True)
    compute = MagicMock(return_value=1)
    lock = MagicMock()
    cache._product_locks[cache.make_key("sku", "mod-a")] = lock
    with invocation_deadline(time.monotonic() + 5) as budget:

        def expire(**kwargs):
            budget.deadline = time.monotonic() - 1
            return True

        lock.acquire.side_effect = expire
        assert cache.get_or_compute("sku", compute, "mod-a") is None
    lock.release.assert_called_once()
    compute.assert_not_called()


def test_product_cancel_releases_local_slot_and_does_not_cache():
    from asyncio import CancelledError

    import pytest

    from app.utils.performance.redis_cache import RedisCache

    cache = IntentCache(scope="product_parse", backend=RedisCache(), enabled=True)
    with pytest.raises(CancelledError):
        cache.get_or_compute("sku", MagicMock(side_effect=CancelledError), "mod-a")
    assert not cache._product_locks
    assert cache.get("sku", "mod-a") is None
    assert cache.get_or_compute("sku", lambda: 1, "mod-a") == 1


def test_product_invalidated_or_expired_lease_cannot_publish_to_redis():
    from app.utils.performance.redis_cache import RedisCache

    redis = MagicMock()
    redis.ping.return_value = True
    redis.get.return_value = None
    redis.set.return_value = True
    redis.delete.return_value = 1
    redis.eval.return_value = 0  # no longer the lease owner
    backend = RedisCache(redis, prefix="isolated:")
    cache = IntentCache(scope="product_parse", backend=backend, enabled=True)
    key = cache.make_key("ABC", "mod")
    lock = backend._make_key(f"lock:{key}")
    value = backend._make_key(key)

    def model():
        cache.invalidate("ABC", "mod")
        return {"product_code": "ABC"}

    assert cache.get_or_compute("ABC", model, "mod", should_cache=bool) == {"product_code": "ABC"}
    redis.delete.assert_called_once_with(lock, value)
    assert all(call.args[0] == lock for call in redis.set.call_args_list)
    publish, release = redis.eval.call_args_list
    assert publish.args[1:4] == (2, lock, value)
    assert release.args[1:3] == (1, lock)
    assert publish.args[4] == release.args[3] == redis.set.call_args.args[1]
    assert not backend._lock_tokens and not backend._local_cache


def test_product_cold_miss_rechecks_cache_without_serializing_other_keys():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, Event, Lock

    from app.utils.performance.redis_cache import RedisCache

    cache = IntentCache(scope="product_parse", backend=RedisCache(), enabled=True)
    ready = Barrier(16)
    gate = Event()
    entered = Event()
    calls = []
    mutex = Lock()

    def model():
        with mutex:
            calls.append(1)
        entered.set()
        assert gate.wait(5)
        return {"product_code": "ABC", "confidence": 1}

    def parse():
        ready.wait(5)
        return cache.get_or_compute("ABC", model, "tenant-a", should_cache=bool)

    with ThreadPoolExecutor(16) as workers:
        results = [workers.submit(parse) for _ in range(16)]
        try:
            assert entered.wait(5)
            for text, tenant in (("abc", "tenant-a"), ("ABC", "tenant-b")):
                assert cache.get_or_compute(text, lambda: 42, tenant, should_cache=bool) == 42
        finally:
            gate.set()
        values = [job.result(timeout=5) for job in results]
    assert len(calls) == 1
    assert all(value == {"product_code": "ABC", "confidence": 1} for value in values)
    values[0]["product_code"] = "changed"
    assert values[1]["product_code"] == "ABC"
    assert cache.get("ABC", "tenant-a")["product_code"] == "ABC"
    assert not cache._product_locks


def test_product_scope_and_failures_are_checked_again_before_publishing():
    from app.utils.performance.redis_cache import RedisCache

    current = ["tenant/actor/model-a"]
    cache = IntentCache(
        scope="product_parse", backend=RedisCache(), enabled=True, reuse_scope=lambda: current[0]
    )
    miss = MagicMock(return_value=None)
    for _ in range(2):
        assert cache.get_or_compute("ABC", miss, "m", should_cache=bool) is None
    assert miss.call_count == 2
    assert not cache._product_locks

    def revoked():
        current[0] = None
        return {"product_code": "revoked"}

    assert cache.get_or_compute("ABC", revoked, "m", should_cache=bool) is None
    current[0] = "tenant/actor/model-a"
    assert cache.get("ABC", "m") is None
    assert cache.get_or_compute("ABC", lambda: 1, "m", should_cache=bool) == 1
    for scope in ("tenant/actor/model-b", "tenant/b/model-a", "other/actor/model-a"):
        current[0] = scope
        assert cache.get("ABC", "m") is None
    assert not cache._product_locks


def test_product_reuse_excludes_unknown_private_and_separately_billed_calls(monkeypatch):
    from types import SimpleNamespace

    from app.domain.context.current_request import tenant_scope
    from app.infrastructure.cache.intent_cache import product_parse_scope
    from app.infrastructure.llm.client import llm_client_scope
    from app.infrastructure.llm.model_admission import (
        model_billing_run_scope,
        model_rate_limit_scope,
    )
    from app.infrastructure.llm.providers import registry

    provider = SimpleNamespace(provider_id="mock", model="alpha")
    monkeypatch.setattr(registry, "get_active_provider", lambda **kwargs: provider)
    with tenant_scope(42):
        assert product_parse_scope() is None
        with model_rate_limit_scope({"tenant_id": 42, "local_user_id": 1}):
            scope = product_parse_scope()
            assert scope
            with model_billing_run_scope("separate"):
                assert product_parse_scope() is None
            with llm_client_scope(object(), "private"):
                assert product_parse_scope() is None
            provider.model = "beta"
            assert product_parse_scope() != scope
            provider.model = "alpha"
        with model_rate_limit_scope({"tenant_id": 42, "local_user_id": 2}):
            assert product_parse_scope() != scope


def test_product_scope_matches_current_session_tenant(monkeypatch):
    from types import SimpleNamespace

    from app.domain.context import current_request
    from app.infrastructure.auth import dependencies
    from app.infrastructure.cache.intent_cache import product_parse_scope
    from app.infrastructure.llm.providers import registry

    user = SimpleNamespace(id=7, tenant_id=21, is_active=True)
    provider = SimpleNamespace(provider_id="mock", model="alpha")
    monkeypatch.setattr(current_request, "get_current_request", lambda: object())
    monkeypatch.setattr(dependencies, "resolve_session_user", lambda request: user)
    monkeypatch.setattr(registry, "get_active_provider", lambda **kwargs: provider)
    with current_request.tenant_scope(21):
        assert product_parse_scope()
        user.tenant_id = 22
        assert product_parse_scope() is None
        user.tenant_id = None
        assert product_parse_scope() is None


def test_product_hit_revalidates_scope_after_cache_io():
    from app.utils.performance.redis_cache import RedisCache

    current = ["tenant/owner/model-a"]

    class ChangingBackend(RedisCache):
        def get(self, key, **kwargs):
            value = super().get(key, **kwargs)
            current[0] = None
            return value

    cache = IntentCache(
        scope="product_parse",
        backend=ChangingBackend(),
        enabled=True,
        reuse_scope=lambda: current[0],
    )
    assert cache.set("ABC", {"product_code": "ABC"}, "mod")
    assert cache.get("ABC", "mod") is None
    current[0] = "tenant/owner/model-a"
    compute = MagicMock(return_value={"product_code": "unexpected"})
    assert cache.get_or_compute("ABC", compute, "mod", should_cache=bool) is None
    compute.assert_not_called()
    assert not cache._product_locks


def test_product_recheck_after_wait_does_not_compute_when_scope_changes_on_miss():
    from app.utils.performance.redis_cache import RedisCache

    current = ["tenant/owner/model-a"]
    calls = []

    class ChangingBackend(RedisCache):
        def get(self, key, **kwargs):
            calls.append(key)
            if len(calls) == 2:
                current[0] = None
            return None

    cache = IntentCache(
        scope="product_parse",
        backend=ChangingBackend(),
        enabled=True,
        reuse_scope=lambda: current[0],
    )
    compute = MagicMock(return_value={"product_code": "unexpected"})
    assert cache.get_or_compute("ABC", compute, "mod", should_cache=bool) is None
    assert len(calls) == 2
    compute.assert_not_called()
    assert not cache._product_locks


def test_product_event_loop_keeps_hits_but_never_waits_for_worker_leases(monkeypatch):
    import asyncio

    from app.utils.performance.redis_cache import RedisCache

    cache = IntentCache(scope="product_parse", backend=RedisCache(), enabled=True)
    model = MagicMock(return_value={"product_code": "ABC"})
    assert cache.get_or_compute("ABC", model, "stock", should_cache=bool) == model.return_value
    slot = MagicMock(side_effect=AssertionError("synchronous wait on an event loop"))
    monkeypatch.setattr(cache, "_product_slot", slot)

    async def parse():
        assert cache.get_or_compute("ABC", model, "stock", should_cache=bool) == model.return_value
        assert cache.get_or_compute("XYZ", model, "stock", should_cache=bool) is None
        assert cache.get("XYZ", "stock") is None

    asyncio.run(parse())
    model.assert_called_once()
    slot.assert_not_called()


def test_product_exception_releases_key_and_does_not_cache_failure():
    import pytest

    from app.utils.performance.redis_cache import RedisCache

    cache = IntentCache(scope="product_parse", backend=RedisCache(), enabled=True)
    model = MagicMock(side_effect=[ValueError("interrupted"), {"product_code": "ABC"}])
    with pytest.raises(ValueError, match="interrupted"):
        cache.get_or_compute("ABC", model, "stock", should_cache=bool)
    assert not cache._product_locks
    assert cache.get("ABC", "stock") is None
    assert cache.get_or_compute("ABC", model, "stock", should_cache=bool) == {"product_code": "ABC"}
    assert model.call_count == 2
    assert not cache._product_locks
