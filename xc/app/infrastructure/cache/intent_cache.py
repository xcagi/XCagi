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

调用方显式传入 mod_id。商品解析保留原始大小写与空白并额外绑定当前主体与模型；
未确认的主体或私有模型不复用商品缓存。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import time
from collections.abc import Callable
from threading import Event, Lock, get_ident
from typing import Any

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
        product_context: Callable[[], tuple] | None = None,
    ):
        self._scope = scope
        self._version = str(version)
        self._default_ttl = int(default_ttl)
        self._backend = backend
        self._backend_lock = Lock()
        self._product_context = product_context
        self._flight_lock = Lock()
        self._flights: dict[str, tuple[int, Event]] = {}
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
            # Product codes are case-sensitive. Results also contain the original raw_data.
            context = self._product_context() if self._product_context else ()
            payload = json.dumps([context, text], ensure_ascii=False).encode()
            digest = hashlib.sha256(payload).hexdigest()
        else:
            digest = _digest(_normalize_text(text))
        return f"{self._scope}:v{self._version}:{tenant}:{digest}"

    def _read(self, backend: RedisCache, key: str) -> Any:
        if self._scope != "product_parse":
            return backend.get(key)
        # The shared Redis TTL and invalidation must win over any stale worker-local copy.
        value = (
            backend.get(key, use_local=False)
            if isinstance(backend, RedisCache)
            else backend.get(key)
        )
        return dict(value) if isinstance(value, dict) else value

    def get(self, text: str, mod_id: str | None = None) -> Any:
        if not self._enabled or not text:
            return None
        backend = self._resolve_backend()
        if backend is None:
            return None
        try:
            return self._read(backend, self.make_key(text, mod_id))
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
                cached = self._read(backend, key)
                if cached is not None:
                    _observe_hit(self._scope, mod_id)
                    return cached
            except RECOVERABLE_ERRORS as e:
                logger.debug("IntentCache lookup failed: %s", e)
                _observe_error(self._scope, "lookup")

        def compute_and_store() -> Any:
            start = time.perf_counter()
            result = compute_fn()
            elapsed = time.perf_counter() - start

            _observe_miss(self._scope, mod_id, elapsed)

            predicate = should_cache or _default_should_cache_intent
            if key is not None and backend is not None:
                try:
                    if predicate(result):
                        if self._scope == "product_parse":
                            if self._product_context and self.make_key(text, mod_id) != key:
                                return result
                            value = dict(result) if isinstance(result, dict) else result
                            if isinstance(backend, RedisCache):
                                backend.set(
                                    key, value, ttl=ttl or self._default_ttl, use_local=False
                                )
                                return result
                        else:
                            value = result
                        backend.set(key, value, ttl=ttl or self._default_ttl)
                except RECOVERABLE_ERRORS as e:
                    logger.debug("IntentCache set failed: %s", e)
                    _observe_error(self._scope, "set")

            return result

        if self._scope != "product_parse" or not key or backend is None:
            return compute_and_store()
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            return compute_and_store()  # Never wait on the event loop.

        # Keep only a completion signal. No value is shared except through the
        # original cache, so failed or non-cacheable results never satisfy a peer.
        ident = get_ident()
        with self._flight_lock:
            flight = self._flights.get(key)
            leader = flight is None and len(self._flights) < 1024
            if leader:
                flight = self._flights[key] = (ident, Event())
        if flight is None or (not leader and flight[0] == ident):
            return compute_and_store()
        token = None
        try:
            if not leader and not flight[1].wait(timeout=30):
                return compute_fn()
            if leader and isinstance(backend, RedisCache):
                # Use the existing bounded, owner-checked Redis lease across workers.
                deadline = time.monotonic() + 30
                while backend.is_available:
                    token = backend.acquire_lock(key, ttl=30)
                    if token or not backend.exists(f"lock:{key}"):
                        break
                    if time.monotonic() >= deadline:
                        return compute_fn()
                    time.sleep(0.05)
            try:
                # Recheck after election as another worker may have just finished.
                current = self.make_key(text, mod_id) if self._product_context else key
                cached = self._read(backend, key) if current == key else None
            except RECOVERABLE_ERRORS:
                _observe_error(self._scope, "lookup")
                return compute_fn()
            if current != key:
                return compute_fn()
            if cached is not None:
                _observe_hit(self._scope, mod_id)
                return cached
            return compute_and_store()
        finally:
            if leader:
                with self._flight_lock:
                    self._flights.pop(key, None)
                    flight[1].set()
            if token:
                backend.release_lock(key, token)

    def invalidate(self, text: str, mod_id: str | None = None) -> None:
        backend = self._resolve_backend()
        if backend is None or not text:
            return
        try:
            backend.delete(self.make_key(text, mod_id))
        except RECOVERABLE_ERRORS as e:
            logger.debug("IntentCache.invalidate failed: %s", e)


def product_cache_context() -> tuple:
    """Identify the current host actor and default product model, without credentials."""
    from app.domain.context.current_request import current_tenant_id, get_current_request
    from app.infrastructure.llm.client import has_request_llm_client
    from app.infrastructure.llm.model_admission import (
        _route_key,
        current_model_owner_id,
        current_model_run_id,
    )
    from app.infrastructure.llm.providers.registry import get_active_provider

    # Never resolve lazy per-request clients just to look up an entry. An
    # independently scoped client may have different account or billing rules.
    if has_request_llm_client():
        raise ValueError("private model scope")
    tenant = current_tenant_id()
    owner = current_model_owner_id()
    request = get_current_request()
    user_id = None
    if request is not None:
        from app.infrastructure.auth.dependencies import resolve_session_user

        user = resolve_session_user(request)
        user_id = getattr(user, "id", None)
        if not user_id or not getattr(user, "is_active", True):
            raise ValueError("unverified product reader")
    if not tenant or not (user_id or owner):
        raise ValueError("unscoped product reader")
    provider = get_active_provider(profile="product_parser")
    if provider is None:
        raise ValueError("unresolved product model")
    return tenant, user_id, owner, current_model_run_id(), _route_key(provider, None)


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
