"""
意图识别 / AI 语义调用的缓存层

设计要点（对应前述讨论里的"四条硬要求"）：

1. **key 归一化**：去前后空白、折叠内部空白、lower；避免"帮我 开单"/"帮我开单"
   两条在 Redis 里各占一个 key，命中率被白白砍半。
2. **版本 + 租户隔离**：key 结构 ``{scope}:v{version}:{mod_id}:{sha256_16}``。
   - ``version`` 随 prompt / 模型升级递增，老缓存自动失效，不用手动 FLUSH；
   - ``mod_id`` 绑定 ``app.request_active_mod_ctx``，天然做到多租户隔离，
     A mod 的缓存不会污染 B mod。
3. **命中/未命中均上报指标**（``intent_cache_*``），跑一周看 hit_rate，
   决定是否保留或扩大接入范围。
4. **永远不让缓存故障变成业务故障**：底层 Redis 异常、序列化异常、甚至
   ``compute_fn`` 以外的任何错误，都降级到原 API 调用。

此模块刻意**不直接依赖 HTTP 请求对象**——调用方显式把
``mod_id`` 传进来，便于单元测试与非 HTTP 场景（Celery、CLI、后台任务）复用。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import time
from _thread import LockType
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from copy import deepcopy
from threading import Lock
from typing import Any
from weakref import WeakValueDictionary

from app.utils.operational_errors import RECOVERABLE_ERRORS
from app.utils.performance.redis_cache import RedisCache, get_redis_cache

logger = logging.getLogger(__name__)

_WHITESPACE_RE = re.compile(r"\s+")

_DEFAULT_SCOPE = "intent"
_DEFAULT_VERSION = os.environ.get("XCAGI_INTENT_CACHE_VERSION", "1")
_DEFAULT_TTL = int(os.environ.get("XCAGI_INTENT_CACHE_TTL", "900"))  # 15 min
_ENABLED = (os.environ.get("XCAGI_INTENT_CACHE_ENABLED", "1") or "1").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}


def _normalize_text(text: str) -> str:
    """粗粒度归一化：足以解决"多余空白 + 大小写"这类低价值差异。

    故意不做更激进的归一化（比如去标点、简繁转换），因为意图识别对
    "你好" vs "你好？"是敏感的，过度归一化会把语义不同的输入合并，
    反而降低准确率。
    """
    if not text:
        return ""
    return _WHITESPACE_RE.sub(" ", text.strip()).lower()


def _digest(text: str) -> str:
    """short sha256 — 16 hex chars ≈ 64 bit，冲撞概率对缓存场景可忽略。"""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


class IntentCache:
    """语义缓存抽象。

    用法（推荐）：

        cache = get_intent_cache()
        result = cache.get_or_compute(
            text=user_text,
            mod_id=get_request_active_mod_id(),
            compute_fn=lambda: recognizer._raw_recognize(user_text),
        )

    直接调用 ``get`` / ``set`` 也可以，但 ``get_or_compute`` 才包含
    完整的指标采集和降级逻辑，**业务代码优先用它**。
    """

    def __init__(
        self,
        scope: str = _DEFAULT_SCOPE,
        version: str = _DEFAULT_VERSION,
        default_ttl: int = _DEFAULT_TTL,
        backend: RedisCache | None = None,
        enabled: bool | None = None,
        reuse_scope: Callable[[], str | None] | None = None,
    ):
        self._scope = scope
        self._version = str(version)
        self._default_ttl = int(default_ttl)
        self._backend = backend
        self._backend_lock = Lock()
        self._reuse_scope = reuse_scope
        self._product_locks: WeakValueDictionary[str, LockType] = WeakValueDictionary()
        self._backend_retry_at = 0.0
        self._enabled = _ENABLED if enabled is None else bool(enabled)

    def _resolve_backend(self) -> RedisCache | None:
        if self._backend is not None:
            return self._backend
        with self._backend_lock:
            if self._backend is not None or time.monotonic() < self._backend_retry_at:
                return self._backend
            try:
                client = _build_redis_client()
                if client is not None:
                    self._backend = get_redis_cache(client)
            except RECOVERABLE_ERRORS as e:
                logger.debug("IntentCache: Redis backend not available: %s", e)
            if self._backend is None:
                self._backend_retry_at = time.monotonic() + 1.0
            return self._backend

    def make_key(self, text: str, mod_id: str | None) -> str:
        tenant = (mod_id or "_global").strip() or "_global"
        if self._scope == "product_parse":
            # Product codes and raw_data are case/whitespace sensitive. Never
            # read an old normalized product entry across model or actor changes.
            scope = self._reuse_scope() if self._reuse_scope else tenant
            if not scope:
                raise ValueError("product cache reuse scope unavailable")
            digest = hashlib.sha256(json.dumps([scope, text]).encode()).hexdigest()
            # Co-locate the value and its lease for atomic Redis Cluster operations.
            return f"{self._scope}:v{self._version}:{tenant}:{{{digest}}}"
        norm = _normalize_text(text)
        return f"{self._scope}:v{self._version}:{tenant}:{_digest(norm)}"

    def get(self, text: str, mod_id: str | None = None) -> Any:
        if not self._enabled or not text:
            return None
        backend = self._resolve_backend()
        if backend is None:
            return None
        try:
            key = self.make_key(text, mod_id)
            cached = self._read_result(backend, key)
            if cached is not None and self._scope == "product_parse":
                return deepcopy(cached) if self._scope_is_current(text, mod_id, key) else None
            return cached
        except RECOVERABLE_ERRORS as e:
            logger.debug("IntentCache.get failed: %s", e)
            _observe_error(self._scope, "get")
            return None

    def set(
        self,
        text: str,
        value: Any,
        mod_id: str | None = None,
        ttl: int | None = None,
    ) -> bool:
        if not self._enabled or not text or value is None:
            return False
        backend = self._resolve_backend()
        if backend is None:
            return False
        try:
            return bool(
                backend.set(self.make_key(text, mod_id), value, ttl=ttl or self._default_ttl)
            )
        except RECOVERABLE_ERRORS as e:
            logger.debug("IntentCache.set failed: %s", e)
            _observe_error(self._scope, "set")
            return False

    def _read_result(self, backend: RedisCache, key: str) -> Any:
        if (
            self._scope == "product_parse"
            and isinstance(backend, RedisCache)
            and backend.has_remote_client
        ):
            # A local copy could outlive Redis TTL or a different worker's invalidation.
            return backend.get(key, use_local=False)
        return backend.get(key)

    @contextmanager
    def _product_slot(self, key: str, backend: RedisCache) -> Iterator[tuple[bool, str | None]]:
        from app.application.tool_execution_deadline import remaining_invocation_seconds

        # A caller only keeps a local lock alive while waiting or computing.
        with self._backend_lock:
            lock = self._product_locks.setdefault(key, Lock())
        wait = remaining_invocation_seconds(15.0)
        deadline = time.monotonic() + wait
        if wait <= 0 or not lock.acquire(timeout=wait):
            yield False, None
            return
        token = None
        try:
            # Reuse the existing expiring Redis lease across workers. Avoid
            # taking a new lease when this process already filled the cache.
            if isinstance(backend, RedisCache) and backend.is_available:
                delay = 0.005
                while backend.get(key, use_local=False) is None:
                    if time.monotonic() >= deadline:
                        yield False, None
                        return
                    token = backend.acquire_lock(key, ttl=120, remember=False)
                    if token is not None or not backend.is_available:
                        break
                    time.sleep(min(delay, max(0.0, deadline - time.monotonic())))
                    delay = min(0.05, delay * 2)
            yield time.monotonic() < deadline and remaining_invocation_seconds(15.0) > 0, token
        finally:
            lock.release()
            if token is not None:
                backend.release_lock(key, token)

    def get_or_compute(
        self,
        text: str,
        compute_fn: Callable[[], Any],
        mod_id: str | None = None,
        ttl: int | None = None,
        should_cache: Callable[[Any], bool] | None = None,
    ) -> Any:
        """先查缓存，未命中则调用 ``compute_fn`` 并回填。

        Args:
            text: 原始用户输入；内部会做归一化 + 哈希，不存明文。
            compute_fn: 真正产生结果的函数（会调 API / 模型），无参。
            mod_id: 租户隔离键；调用方通常传 ``get_request_active_mod_id()``。
            ttl: 本次覆盖默认 TTL；None 走构造时的默认值。
            should_cache: 过滤不值得缓存的结果（如 intent=unk、confidence=0）。
                默认规则见 :func:`_default_should_cache_intent`。

        永远返回 ``compute_fn`` 的结果语义——缓存层自身异常不抛出。
        """

        if not self._enabled:
            return compute_fn()

        key = None
        backend = self._resolve_backend()
        if backend is not None and text:
            try:
                key = self.make_key(text, mod_id)
                cached = self._read_result(backend, key)
                if cached is not None:
                    if self._scope == "product_parse" and not self._scope_is_current(
                        text, mod_id, key
                    ):
                        return None
                    _observe_hit(self._scope, mod_id)
                    return deepcopy(cached) if self._scope == "product_parse" else cached
            except RECOVERABLE_ERRORS as e:
                logger.debug("IntentCache lookup failed: %s", e)
                _observe_error(self._scope, "lookup")

        if key is not None and backend is not None and self._scope == "product_parse":
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                pass
            else:
                # The synchronous product parser already falls back to rules on
                # an event loop. Never wait here for a worker lock or Redis lease.
                return None
            with self._product_slot(key, backend) as (acquired, token):
                if not acquired:
                    # Product parsing already falls back to rules on timeout.
                    return None
                if not self._scope_is_current(text, mod_id, key):
                    return None
                try:
                    cached = self._read_result(backend, key)
                    # The actor or model can change while the backend serves a
                    # hit or miss. Do not publish or bill a superseded lookup.
                    if not self._scope_is_current(text, mod_id, key):
                        return None
                    if cached is not None:
                        _observe_hit(self._scope, mod_id)
                        return deepcopy(cached)
                except RECOVERABLE_ERRORS:
                    _observe_error(self._scope, "lookup")
                    key = None
                return self._compute(
                    text, mod_id, compute_fn, should_cache, backend, key, ttl, token
                )

        return self._compute(text, mod_id, compute_fn, should_cache, backend, key, ttl)

    def _scope_is_current(self, text: str, mod_id: str | None, key: str) -> bool:
        try:
            return self.make_key(text, mod_id) == key
        except RECOVERABLE_ERRORS:
            return False

    def _compute(
        self,
        text: str,
        mod_id: str | None,
        compute_fn: Callable[[], Any],
        should_cache: Callable[[Any], bool] | None,
        backend: RedisCache | None,
        key: str | None,
        ttl: int | None,
        token: str | None = None,
    ) -> Any:
        if self._scope == "product_parse":
            from app.application.tool_execution_deadline import remaining_invocation_seconds

            if remaining_invocation_seconds(15.0) <= 0:
                return None
        start = time.perf_counter()
        result = compute_fn()
        elapsed = time.perf_counter() - start

        _observe_miss(self._scope, mod_id, elapsed)

        predicate = should_cache or _default_should_cache_intent
        if key is not None and backend is not None:
            try:
                if predicate(result):
                    if self._scope == "product_parse":
                        if not self._scope_is_current(text, mod_id, key):
                            return None
                        if isinstance(backend, RedisCache) and backend.has_remote_client:
                            if token:
                                backend.publish_locked(key, token, result, ttl or self._default_ttl)
                        else:
                            backend.set(key, deepcopy(result), ttl=ttl or self._default_ttl)
                    else:
                        backend.set(key, result, ttl=ttl or self._default_ttl)
            except RECOVERABLE_ERRORS as e:
                logger.debug("IntentCache set failed: %s", e)
                _observe_error(self._scope, "set")

        return result

    def invalidate(self, text: str, mod_id: str | None = None) -> None:
        backend = self._resolve_backend()
        if backend is None or not text:
            return
        try:
            key = self.make_key(text, mod_id)
            if self._scope == "product_parse" and isinstance(backend, RedisCache):
                backend.delete(f"lock:{key}", key)
            else:
                backend.delete(key)
        except RECOVERABLE_ERRORS as e:
            logger.debug("IntentCache.invalidate failed: %s", e)


def product_parse_scope() -> str | None:
    """Only a live host actor on an identifiable shared route may reuse a parse."""
    from app.domain.context.current_request import current_tenant_id, get_current_request
    from app.infrastructure.auth.dependencies import resolve_session_user
    from app.infrastructure.llm.client import has_request_llm_client
    from app.infrastructure.llm.model_admission import (
        _route_key,
        current_model_owner_id,
        current_model_run_id,
    )
    from app.infrastructure.llm.providers.openai_compatible_provider import OpenAICompatibleProvider
    from app.infrastructure.llm.providers.registry import get_active_provider

    # Never fold a separately billed run, a request-private client, or an
    # unidentified actor into a process-wide model cache.
    tenant = current_tenant_id()
    if not tenant or has_request_llm_client() or current_model_run_id():
        return None
    request = get_current_request()
    owner = current_model_owner_id()
    if request is not None:
        user = resolve_session_user(request)
        if (
            not user
            or not getattr(user, "is_active", False)
            or getattr(user, "tenant_id", None) != tenant
        ):
            return None
        actor = str(getattr(user, "id", "") or "")
        if not actor or (owner and owner != actor):
            return None
        owner = actor
    if not owner:
        return None
    provider = get_active_provider(profile="product_parser")
    if provider is None:
        return None
    # A lazily created adapter changes the route fingerprint on its first call.
    # Resolve its configuration before taking the lease, without running inference.
    for _ in range(8):
        inner = getattr(provider, "_inner", None)
        if inner is None or inner is provider:
            break
        provider = inner
    if isinstance(provider, OpenAICompatibleProvider) and provider._ensure_adapter() is None:
        return None
    return json.dumps([tenant, owner, _route_key(provider, None)])


def _default_should_cache_intent(result: Any) -> bool:
    """默认不缓存"没识别出来"的结果——等下一次重试有新引擎兜底。"""
    if result is None:
        return False
    if isinstance(result, dict):
        intent = result.get("intent")
        conf = result.get("confidence") or 0
        if not intent or intent == "unk":
            return False
        if conf is not None and float(conf) <= 0:
            return False
    return True


# ---------------------------------------------------------------------------
# backend / metrics helpers
# ---------------------------------------------------------------------------


def _build_redis_client():
    """按 ``CACHE_REDIS_URL`` 惰性构建 redis 连接；失败返回 ``None``。

    之所以自己构建而不是复用 ``init_redis_cache_from_app``，是因为后者
    依赖应用实例；DDD 迁移过程里我们优先让 domain 层可脱壳运行。
    """
    try:
        import redis
    except RECOVERABLE_ERRORS:
        return None
    url = (
        os.environ.get("CACHE_REDIS_URL")
        or os.environ.get("REDIS_URL")
        or "redis://localhost:6379/0"
    )
    try:
        client = redis.from_url(url, decode_responses=True, socket_connect_timeout=1)
        client.ping()
        return client
    except RECOVERABLE_ERRORS as e:
        logger.debug("IntentCache: redis.from_url(%s) failed: %s", url, e)
        return None


def _observe_hit(scope: str, mod_id: str | None) -> None:
    try:
        from app.utils import metrics as _m

        _m.intent_cache_hits_total.labels(scope=scope, mod_id=mod_id or "_global").inc()
    except RECOVERABLE_ERRORS:
        pass


def _observe_miss(scope: str, mod_id: str | None, elapsed_sec: float) -> None:
    try:
        from app.utils import metrics as _m

        _m.intent_cache_misses_total.labels(scope=scope, mod_id=mod_id or "_global").inc()
        _m.intent_cache_compute_seconds.labels(scope=scope).observe(elapsed_sec)
    except RECOVERABLE_ERRORS:
        pass


def _observe_error(scope: str, stage: str) -> None:
    try:
        from app.utils import metrics as _m

        _m.intent_cache_errors_total.labels(scope=scope, stage=stage).inc()
    except RECOVERABLE_ERRORS:
        pass


# ---------------------------------------------------------------------------
# singletons
# ---------------------------------------------------------------------------

_default_intent_cache: IntentCache | None = None


def get_intent_cache() -> IntentCache:
    """``scope=intent`` 的默认单例。其他 scope（embedding、product_parse）
    可以自己 ``IntentCache(scope="embedding", version="1", default_ttl=7*86400)``。
    """
    global _default_intent_cache
    if _default_intent_cache is None:
        _default_intent_cache = IntentCache()
    return _default_intent_cache
