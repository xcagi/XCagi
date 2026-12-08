"""桌面 fast-start 延后加载开关与调度（隔离导入，避免拉全量 factory）。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI

_MODULE_PATH = Path(__file__).resolve().parents[2] / "app" / "fastapi_app" / "deferred_startup.py"
_NODE_ROLE_PATH = Path(__file__).resolve().parents[2] / "app" / "node_role.py"


def _load_deferred_startup():
    name = "xcagi_deferred_startup_isolated"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, _MODULE_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _load_node_role():
    name = "xcagi_node_role_isolated"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, _NODE_ROLE_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        (None, True),
        ("1", True),
        ("true", True),
        ("0", False),
        ("false", False),
        ("off", False),
        ("no", False),
    ],
)
def test_desktop_fast_start_enabled(monkeypatch, env, expected):
    mod = _load_deferred_startup()
    if env is None:
        monkeypatch.delenv("XCAGI_DESKTOP_FAST_START", raising=False)
    else:
        monkeypatch.setenv("XCAGI_DESKTOP_FAST_START", env)
    assert mod._desktop_fast_start_enabled() is expected


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        (None, False),
        ("0", False),
        ("false", False),
        ("1", True),
        ("true", True),
        ("on", True),
        ("yes", True),
    ],
)
def test_passive_node_enabled(monkeypatch, env, expected):
    mod = _load_node_role()
    if env is None:
        monkeypatch.delenv("XCAGI_PASSIVE_NODE", raising=False)
    else:
        monkeypatch.setenv("XCAGI_PASSIVE_NODE", env)
    assert mod.passive_node_enabled() is expected


@pytest.mark.asyncio
async def test_schedule_deferred_startup_is_idempotent(monkeypatch):
    mod = _load_deferred_startup()
    monkeypatch.setenv("XCAGI_DESKTOP_FAST_START", "1")
    app = FastAPI()
    await mod.schedule_deferred_heavy_startup(app)
    first = app.state.deferred_startup_task
    await mod.schedule_deferred_heavy_startup(app)
    assert app.state.deferred_startup_task is first
    await mod.cancel_deferred_heavy_startup(app)


@pytest.mark.asyncio
async def test_schedule_skipped_when_fast_start_disabled(monkeypatch):
    mod = _load_deferred_startup()
    monkeypatch.setenv("XCAGI_DESKTOP_FAST_START", "0")
    app = FastAPI()
    await mod.schedule_deferred_heavy_startup(app)
    assert not hasattr(app.state, "deferred_startup_task")


@pytest.mark.asyncio
async def test_deferred_failure_is_visible_at_shutdown():
    import asyncio
    from app.runtime_integrity import runtime_integrity_snapshot

    mod = _load_deferred_startup()
    app = FastAPI()

    async def failed():
        raise RuntimeError("failed startup")

    app.state.deferred_startup_task = asyncio.create_task(failed())
    await asyncio.sleep(0)
    await mod.cancel_deferred_heavy_startup(app)
    assert runtime_integrity_snapshot(app)["status"] == "unhealthy"


@pytest.mark.asyncio
async def test_deferred_failure_is_observed_as_required_runtime_failure(monkeypatch):
    from app.runtime_integrity import runtime_integrity_snapshot

    mod = _load_deferred_startup()
    monkeypatch.setenv("XCAGI_DESKTOP_FAST_START", "1")
    app = FastAPI()

    async def fail(_app):
        raise RuntimeError("startup fault")

    monkeypatch.setattr(mod, "_deferred_heavy_startup", fail)
    await mod.schedule_deferred_heavy_startup(app)
    assert runtime_integrity_snapshot(app)["status"] == "unhealthy"
    await app.state.deferred_startup_task
    state = runtime_integrity_snapshot(app)
    assert state["status"] == "unhealthy"
    assert any(item["component"] == "deferred_startup" for item in state["blockers"])


@pytest.mark.asyncio
@pytest.mark.parametrize("available", [True, False])
async def test_deferred_performance_ping_does_not_block_health(monkeypatch, available):
    import asyncio
    import threading

    import httpx

    from app.utils.performance.performance_initializer import PerformanceOptimizer
    from app.utils.performance.redis_cache import RedisCache

    started = threading.Event()
    release = threading.Event()
    worker_threads = []
    completed = []
    loop_thread = threading.get_ident()

    class Client:
        def ping(self):
            worker_threads.append(threading.get_ident())
            started.set()
            if not release.wait(5):
                raise AssertionError("event loop did not release Redis probe")
            return available

    app = FastAPI()

    @app.get("/health")
    async def health():
        return {"ok": True}

    optimizer = PerformanceOptimizer()
    cache = RedisCache(Client())

    def prepare(_app):
        assert threading.get_ident() == loop_thread
        return cache

    def finish(value, _start):
        completed.append((value, threading.get_ident()))
        optimizer._initialized = True

    monkeypatch.setattr(optimizer, "_prepare_redis_cache", prepare)
    monkeypatch.setattr(optimizer, "_initialize_components", finish)
    task = asyncio.create_task(optimizer.initialize_deferred(app))
    try:
        assert await asyncio.to_thread(started.wait, 2)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await asyncio.wait_for(client.get("/health"), timeout=1)
        assert response.json() == {"ok": True}
        assert not task.done()
        assert not completed
    finally:
        release.set()
        await task
    assert worker_threads != [loop_thread]
    assert len(worker_threads) == 1
    assert completed == [(available, loop_thread)]
    await optimizer.initialize_deferred(app)
    assert len(worker_threads) == 1
    assert len(completed) == 1


@pytest.mark.asyncio
async def test_deferred_performance_cancel_does_not_finish_initialization(monkeypatch):
    import asyncio
    import threading

    from app.utils.performance.performance_initializer import PerformanceOptimizer
    from app.utils.performance.redis_cache import RedisCache

    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    class Client:
        def ping(self):
            started.set()
            try:
                return release.wait(5)
            finally:
                finished.set()

    optimizer = PerformanceOptimizer()
    monkeypatch.setattr(optimizer, "_prepare_redis_cache", lambda _app: RedisCache(Client()))

    def unexpected_finish(*_args):
        pytest.fail("cancelled startup must not finish initialization")

    monkeypatch.setattr(optimizer, "_initialize_components", unexpected_finish)
    task = asyncio.create_task(optimizer.initialize_deferred())
    try:
        assert await asyncio.to_thread(started.wait, 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        release.set()
        await asyncio.to_thread(finished.wait, 2)
    assert finished.is_set()
    assert not optimizer._initialized


@pytest.mark.asyncio
@pytest.mark.parametrize("cache", [None, "unavailable"])
async def test_deferred_performance_redis_failure_remains_optional(monkeypatch, cache):
    from app.utils.performance.performance_initializer import PerformanceOptimizer

    class Unavailable:
        @property
        def is_available(self):
            raise OSError("Redis unavailable")

    optimizer = PerformanceOptimizer()
    results = []
    monkeypatch.setattr(
        optimizer, "_prepare_redis_cache", lambda _app: Unavailable() if cache else None
    )
    monkeypatch.setattr(
        optimizer, "_initialize_components", lambda available, _start: results.append(available)
    )
    await optimizer.initialize_deferred()
    assert results == [False]
