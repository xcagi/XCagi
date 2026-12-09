"""Regression: local roster health must not block the ASGI event loop."""

import asyncio
import logging
import threading

import anyio.to_thread
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.application import local_duty_graph_health
from app.application.admin_control.protocols import ErrorPolicy
from app.fastapi_routes.admin_control import employees
from app.fastapi_routes.admin_control.employees import LocalEmployees
from app.fastapi_routes.domains.misc import helpers


def _app() -> FastAPI:
    app = FastAPI()
    controller = LocalEmployees(errors=ErrorPolicy(lambda: (OSError,), logging.getLogger(__name__)))
    app.get("/duty")(controller.local_duty_graph_health)

    @app.get("/health")
    async def health():
        return {"ok": True}

    return app


def test_duty_health_lock_wait_does_not_block_other_requests(monkeypatch):
    lock = threading.RLock()
    acquired = threading.Event()
    release = threading.Event()
    timed_out = threading.Event()
    entered = threading.Event()
    payload = {"success": True, "source": "local", "employee_cron_jobs": []}

    def hold_scheduler_lock():
        with lock:
            acquired.set()
            if not release.wait(timeout=5):
                timed_out.set()

    def build_health():
        entered.set()
        with lock:
            return payload

    monkeypatch.setattr(helpers, "_session_id_from_request", lambda request: "test")
    monkeypatch.setattr(local_duty_graph_health, "build_local_duty_graph_health", build_health)
    holder = threading.Thread(target=hold_scheduler_lock, daemon=True)
    holder.start()

    async def exercise():
        async with AsyncClient(
            transport=ASGITransport(app=_app()), base_url="http://test"
        ) as client:
            duty = asyncio.create_task(client.get("/duty"))
            try:

                async def wait_for_builder():
                    while not entered.is_set():
                        await asyncio.sleep(0.001)

                await asyncio.wait_for(wait_for_builder(), timeout=5)
                health = await client.get("/health")
                assert health.status_code == 200
                assert health.json() == {"ok": True}
                # Health must return before the lock holder releases, not simply
                # within a timing threshold on a potentially loaded runner.
                assert not timed_out.is_set()
                assert not duty.done()
            finally:
                release.set()
                response = await duty
            assert response.status_code == 200
            assert response.json() == payload

    try:
        assert acquired.wait(timeout=5)
        asyncio.run(exercise())
    finally:
        release.set()
        holder.join(timeout=5)
    assert not holder.is_alive()


def test_duty_health_unauthenticated_does_not_enter_builder(monkeypatch):
    monkeypatch.setattr(helpers, "_session_id_from_request", lambda request: "")

    def unexpected_build():
        raise AssertionError("unauthenticated request entered health builder")

    monkeypatch.setattr(local_duty_graph_health, "build_local_duty_graph_health", unexpected_build)

    async def exercise():
        async with AsyncClient(
            transport=ASGITransport(app=_app()), base_url="http://test"
        ) as client:
            response = await client.get("/duty")
            assert response.status_code == 401
            assert response.json()["success"] is False

    asyncio.run(exercise())


async def _until(predicate):
    async def wait():
        while not predicate():
            await asyncio.sleep(0.001)

    await asyncio.wait_for(wait(), timeout=2)


@pytest.mark.asyncio
async def test_deadline_and_cancel_keep_one_worker_then_read_fresh(monkeypatch):
    release = threading.Event()
    calls = []
    value = {"revision": 1}

    def build():
        calls.append(1)
        assert release.wait(5)
        return {"success": True, **value}

    monkeypatch.setattr(employees, "_DUTY_HEALTH_WAIT_SECONDS", 0.02, raising=False)
    monkeypatch.setattr(
        helpers, "_session_id_from_request", lambda r: r.headers.get("X-Session-ID", "")
    )
    monkeypatch.setattr(local_duty_graph_health, "build_local_duty_graph_health", build)
    limiter = anyio.to_thread.current_default_thread_limiter()
    async with AsyncClient(transport=ASGITransport(app=_app()), base_url="http://test") as client:
        first = asyncio.create_task(client.get("/duty", headers={"X-Session-ID": "one"}))
        cancelled = None
        try:
            await _until(lambda: len(calls) == 1)
            cancelled = asyncio.create_task(client.get("/duty", headers={"X-Session-ID": "two"}))
            await asyncio.sleep(0)
            cancelled.cancel()
            with pytest.raises(asyncio.CancelledError):
                await cancelled
            for _ in range(3):
                responses = await asyncio.wait_for(
                    asyncio.gather(
                        *(client.get("/duty", headers={"X-Session-ID": "three"}) for _ in range(4))
                    ),
                    timeout=1,
                )
                assert all(
                    r.status_code == 503
                    and r.json()["error_code"] == "duty_graph_health_busy"
                    and r.headers["Retry-After"] == "1"
                    and not r.json()["success"]
                    for r in responses
                )
                assert len(calls) == 1 and limiter.borrowed_tokens == 1
            assert (await first).status_code == 503
            assert (await client.get("/duty")).status_code == 401
            assert len(calls) == 1 and limiter.statistics().tasks_waiting == 0
        finally:
            release.set()
            await asyncio.gather(first, *([cancelled] if cancelled else []), return_exceptions=True)
            await _until(lambda: limiter.borrowed_tokens == 0)
        for revision in (2, 3):
            value["revision"] = revision
            response = await client.get("/duty", headers={"X-Session-ID": "one"})
            assert response.status_code == 200 and response.json()["revision"] == revision
        assert len(calls) == 3


@pytest.mark.asyncio
async def test_abandoned_observation_failure_is_retrieved_and_allows_retry(monkeypatch, caplog):
    release = threading.Event()
    calls = []

    def build():
        calls.append(1)
        if len(calls) == 1:
            assert release.wait(5)
            raise OSError("controlled health read failure")
        return {"success": True}

    monkeypatch.setattr(employees, "_DUTY_HEALTH_WAIT_SECONDS", 0.02, raising=False)
    monkeypatch.setattr(helpers, "_session_id_from_request", lambda r: "test")
    monkeypatch.setattr(local_duty_graph_health, "build_local_duty_graph_health", build)
    limiter = anyio.to_thread.current_default_thread_limiter()
    loop = asyncio.get_running_loop()
    previous, unhandled = loop.get_exception_handler(), []
    loop.set_exception_handler(lambda _loop, context: unhandled.append(context))
    try:
        async with AsyncClient(
            transport=ASGITransport(app=_app()), base_url="http://test"
        ) as client:
            response = await asyncio.wait_for(client.get("/duty"), timeout=1)
            assert response.status_code == 503
            release.set()
            await _until(lambda: limiter.borrowed_tokens == 0)
            await asyncio.sleep(0)
            assert (await client.get("/duty")).json() == {"success": True}
        assert len(calls) == 2 and not unhandled
        assert "controlled health read failure" in caplog.text
    finally:
        release.set()
        await _until(lambda: limiter.borrowed_tokens == 0)
        loop.set_exception_handler(previous)


@pytest.mark.asyncio
async def test_inflight_health_observations_are_isolated_by_app(monkeypatch):
    release = threading.Event()
    calls = []

    def build():
        calls.append(1)
        assert release.wait(5)
        return {"success": True}

    monkeypatch.setattr(helpers, "_session_id_from_request", lambda r: "test")
    monkeypatch.setattr(local_duty_graph_health, "build_local_duty_graph_health", build)
    async with (
        AsyncClient(transport=ASGITransport(app=_app()), base_url="http://one") as one,
        AsyncClient(transport=ASGITransport(app=_app()), base_url="http://two") as two,
    ):
        requests = [asyncio.create_task(client.get("/duty")) for client in (one, two)]
        try:
            await _until(lambda: len(calls) == 2)
        finally:
            release.set()
            responses = await asyncio.gather(*requests)
        assert all(response.status_code == 200 for response in responses)
