"""HTTP 全局限流与认证路径专用限流。"""

from __future__ import annotations

import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.middleware.auth_rate_limit import AuthRateLimitMiddleware
from app.middleware.global_rate_limit import GlobalRateLimitMiddleware
from app.utils.resilience import rate_limiter as rate_limiter_mod


@pytest.fixture(autouse=True)
def _reset_rate_limiter_state(monkeypatch):
    monkeypatch.delenv("CACHE_REDIS_URL", raising=False)
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("XCAGI_REDIS_URL", raising=False)
    rate_limiter_mod._redis_client = None
    rate_limiter_mod._redis_init_attempted = False
    rate_limiter_mod._rate_limiters.clear()
    rate_limiter_mod._circuit_breakers.clear()
    yield
    rate_limiter_mod._redis_client = None
    rate_limiter_mod._redis_init_attempted = False
    rate_limiter_mod._rate_limiters.clear()
    rate_limiter_mod._circuit_breakers.clear()


@pytest.fixture
def rate_limit_app():
    app = FastAPI()

    @app.get("/api/health")
    def health():
        return {"success": True}

    @app.post("/api/auth/login")
    @app.post("/api/auth/offline-login")
    def login():
        return {"success": True}

    @app.get("/api/other/ping")
    def ping():
        return {"success": True}

    @app.get("/api/platform-shell/deliverable-status")
    def deliverable():
        return {"success": True}

    app.add_middleware(GlobalRateLimitMiddleware)
    app.add_middleware(AuthRateLimitMiddleware)
    return app


@pytest.mark.parametrize("path", ["/api/auth/login", "/api/auth/offline-login"])
def test_auth_rate_limit_returns_429(monkeypatch, rate_limit_app, path):
    monkeypatch.setenv("XCAGI_AUTH_RATE_LIMIT", "1")
    monkeypatch.setenv("XCAGI_AUTH_RATE_LIMIT_MAX", "2")
    monkeypatch.setenv("XCAGI_AUTH_RATE_LIMIT_WINDOW", "60")
    monkeypatch.setenv("XCAGI_GLOBAL_RATE_LIMIT", "0")
    monkeypatch.setenv("CACHE_REDIS_URL", "")
    client = TestClient(rate_limit_app)
    for _ in range(2):
        r = client.post(path, json={"username": "a", "password": "b"})
        assert r.status_code == 200
    r3 = client.post(path, json={"username": "a", "password": "b"})
    assert r3.status_code == 429
    assert r3.headers.get("Retry-After")
    body = r3.json()
    assert body.get("code") == "RATE_LIMITED"


def test_global_rate_limit_returns_429(monkeypatch, rate_limit_app):
    monkeypatch.setenv("XCAGI_AUTH_RATE_LIMIT", "0")
    monkeypatch.setenv("XCAGI_GLOBAL_RATE_LIMIT", "1")
    monkeypatch.setenv("XCAGI_GLOBAL_RATE_LIMIT_MAX", "2")
    monkeypatch.setenv("XCAGI_GLOBAL_RATE_LIMIT_WINDOW", "60")
    monkeypatch.setenv("CACHE_REDIS_URL", "")
    client = TestClient(rate_limit_app)
    for _ in range(2):
        assert client.get("/api/other/ping").status_code == 200
    r = client.get("/api/other/ping")
    assert r.status_code == 429
    assert r.headers.get("Retry-After")
    assert r.json().get("code") == "RATE_LIMITED"


def test_global_rate_limit_disabled_in_desktop_mode(monkeypatch, rate_limit_app):
    monkeypatch.setenv("XCAGI_AUTH_RATE_LIMIT", "0")
    monkeypatch.setenv("XCAGI_GLOBAL_RATE_LIMIT", "1")
    monkeypatch.setenv("XCAGI_GLOBAL_RATE_LIMIT_MAX", "1")
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
    monkeypatch.setenv("CACHE_REDIS_URL", "")
    client = TestClient(rate_limit_app)
    for _ in range(5):
        assert client.get("/api/other/ping").status_code == 200


@pytest.mark.parametrize("probe", ["/api/ping", "/api/desktop/status"])
def test_startup_probe_survives_exhausted_global_bucket(monkeypatch, rate_limit_app, probe):
    monkeypatch.delenv("XCAGI_DESKTOP_MODE", raising=False)
    monkeypatch.setenv("XCAGI_AUTH_RATE_LIMIT", "0")
    monkeypatch.setenv("XCAGI_GLOBAL_RATE_LIMIT", "1")
    monkeypatch.setenv("XCAGI_GLOBAL_RATE_LIMIT_MAX", "1")
    rate_limit_app.add_api_route(probe, lambda: {"ready": True})
    rate_limit_app.add_api_route(probe + "/business", lambda: {"ready": True})
    client = TestClient(rate_limit_app)
    assert client.get(probe + "/business").status_code == 200
    assert client.get(probe + "/business").status_code == 429
    for _ in range(3):
        assert client.get(probe).json() == {"ready": True}


def test_global_rate_limit_skips_platform_shell(monkeypatch, rate_limit_app):
    monkeypatch.setenv("XCAGI_AUTH_RATE_LIMIT", "0")
    monkeypatch.setenv("XCAGI_GLOBAL_RATE_LIMIT", "1")
    monkeypatch.setenv("XCAGI_GLOBAL_RATE_LIMIT_MAX", "1")
    monkeypatch.setenv("CACHE_REDIS_URL", "")
    client = TestClient(rate_limit_app)
    for _ in range(5):
        assert client.get("/api/platform-shell/deliverable-status").status_code == 200


@pytest.mark.parametrize("auth", [True, False])
@pytest.mark.parametrize("trusted", [True, False])
def test_proxy_clients_share_only_their_own_rate_bucket(monkeypatch, rate_limit_app, auth, trusted):
    monkeypatch.delenv("XCAGI_DESKTOP_MODE", raising=False)
    monkeypatch.setenv("LAN_TRUSTED_PROXIES", "10.20.0.0/24" if trusted else "192.0.2.1")
    monkeypatch.setenv("XCAGI_AUTH_RATE_LIMIT", "1" if auth else "0")
    monkeypatch.setenv("XCAGI_GLOBAL_RATE_LIMIT", "0" if auth else "1")
    monkeypatch.setenv("XCAGI_AUTH_RATE_LIMIT_MAX", "1")
    monkeypatch.setenv("XCAGI_GLOBAL_RATE_LIMIT_MAX", "1")
    path = "/api/auth/login" if auth else "/api/other/ping"
    method = "POST" if auth else "GET"
    with TestClient(rate_limit_app, client=("10.20.0.2", 50000)) as client:

        def call(forwarded):
            return client.request(method, path, headers={"X-Forwarded-For": forwarded})

        assert call("198.51.100.8").status_code == 200
        assert call("198.51.100.9").status_code == (200 if trusted else 429)
        exhausted = call("198.51.100.8")
        assert exhausted.status_code == 429
        assert int(exhausted.headers["Retry-After"]) >= 1
        # A claimed leftmost address cannot evade the rightmost untrusted hop.
        assert call("203.0.113.99, 198.51.100.8, 10.20.0.3").status_code == 429


@pytest.mark.parametrize("auth", [False, True])
async def test_running_backend_does_not_block_health_or_duplicate_checks(
    monkeypatch, rate_limit_app, auth
):
    import asyncio
    import threading

    import httpx

    monkeypatch.delenv("XCAGI_DESKTOP_MODE", raising=False)
    monkeypatch.setenv("XCAGI_AUTH_RATE_LIMIT", "1" if auth else "0")
    monkeypatch.setenv("XCAGI_GLOBAL_RATE_LIMIT", "0" if auth else "1")
    entered, release = threading.Event(), threading.Event()
    calls = []

    def check(user_id, endpoint, max_requests, window_seconds):
        calls.append((user_id, endpoint, threading.get_ident()))
        entered.set()
        assert release.wait(3), "the health probe could not run while the backend was waiting"
        return {"allowed": True, "remaining": 17}

    monkeypatch.setattr(rate_limiter_mod, "check_rate_limit", check)
    transport = httpx.ASGITransport(app=rate_limit_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://local") as client:
        method, path = ("POST", "/api/auth/login") if auth else ("GET", "/api/other/ping")
        original = asyncio.create_task(client.request(method, path))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            probe = await asyncio.wait_for(client.get("/api/health"), timeout=2)
            assert probe.status_code == 200 and not original.done()
        finally:
            release.set()
        reply = await original
        assert reply.status_code == 200
        if not auth:
            assert reply.headers["X-RateLimit-Remaining"] == "17"
        assert len(calls) == 1 and calls[0][2] != threading.get_ident()


async def test_cancelled_running_check_keeps_slot_until_physical_exit(monkeypatch):
    import asyncio
    import threading

    gate = threading.BoundedSemaphore(1)
    entered, release = threading.Event(), threading.Event()

    def check(*args):
        entered.set()
        release.wait(3)
        return {"allowed": True}

    monkeypatch.setattr(rate_limiter_mod, "_HTTP_RATE_SLOTS", gate)
    monkeypatch.setattr(rate_limiter_mod, "check_rate_limit", check)

    async def call():
        return await rate_limiter_mod.check_http_rate_limit(
            "client", "path", max_requests=2, window_seconds=60
        )

    original = asyncio.create_task(call())
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        original.cancel()
        with pytest.raises(asyncio.CancelledError):
            await original
        assert (await call())["allowed"] is False
    finally:
        release.set()
    assert await asyncio.to_thread(gate.acquire, True, 2)
    gate.release()
    assert (await call())["allowed"] is True


def test_unknown_global_groups_share_bounded_bucket(monkeypatch, rate_limit_app):
    monkeypatch.delenv("XCAGI_DESKTOP_MODE", raising=False)
    monkeypatch.setenv("XCAGI_AUTH_RATE_LIMIT", "0")
    monkeypatch.setenv("XCAGI_GLOBAL_RATE_LIMIT", "1")
    monkeypatch.setenv("XCAGI_GLOBAL_RATE_LIMIT_MAX", "2")
    with TestClient(rate_limit_app) as client:
        assert client.get("/api/missing-a/path").status_code == 404
        assert client.get("/api/missing-b/path").status_code == 404
        for index in range(20):
            reply = client.get(f"/api/missing-{index}/path")
            assert reply.status_code == 429
            assert int(reply.headers["Retry-After"]) >= 1
        assert set(rate_limiter_mod._rate_limiters) == {"global-unregistered"}
        assert client.get("/api/other/ping").status_code == 200
        assert client.get("/api/other/ping").status_code == 200
        assert client.get("/api/other/ping").status_code == 429
        assert set(rate_limiter_mod._rate_limiters) == {"global-unregistered", "global:other"}


def test_global_bucket_refreshes_for_deferred_routes(monkeypatch, rate_limit_app):
    monkeypatch.delenv("XCAGI_DESKTOP_MODE", raising=False)
    monkeypatch.setenv("XCAGI_AUTH_RATE_LIMIT", "0")
    monkeypatch.setenv("XCAGI_GLOBAL_RATE_LIMIT", "1")
    monkeypatch.setenv("XCAGI_GLOBAL_RATE_LIMIT_MAX", "1")
    with TestClient(rate_limit_app) as client:
        assert client.get("/api/other/ping").status_code == 200
        assert client.get("/api/other/ping").status_code == 429
        rate_limit_app.add_api_route("/api/deferred/ping", lambda: {"ready": True})
        assert client.get("/api/deferred/ping").status_code == 200
        assert client.get("/api/deferred/ping").status_code == 429
        assert client.get("/api/other/ping").status_code == 429
        assert set(rate_limiter_mod._rate_limiters) == {"global:other", "global:deferred"}


def test_auth_subpaths_share_original_policy_bucket(monkeypatch, rate_limit_app):
    monkeypatch.setenv("XCAGI_AUTH_RATE_LIMIT", "1")
    monkeypatch.setenv("XCAGI_AUTH_RATE_LIMIT_MAX", "2")
    monkeypatch.setenv("XCAGI_GLOBAL_RATE_LIMIT", "0")
    with TestClient(rate_limit_app) as client:
        assert client.post("/api/auth/login/missing-a").status_code == 404
        assert client.post("/api/auth/login").status_code == 200
        for index in range(20):
            reply = client.post(f"/api/auth/login/missing-{index}")
            assert reply.status_code == 429
            assert int(reply.headers["Retry-After"]) >= 1
        assert set(rate_limiter_mod._rate_limiters) == {"auth:/api/auth/login"}
        assert client.post("/api/auth/offline-login").status_code == 200
        assert client.post("/api/auth/offline-login").status_code == 200
        assert client.post("/api/auth/offline-login").status_code == 429
        assert set(rate_limiter_mod._rate_limiters) == {
            "auth:/api/auth/login",
            "auth:/api/auth/offline-login",
        }
