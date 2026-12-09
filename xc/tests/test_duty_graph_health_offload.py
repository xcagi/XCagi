"""Regression: local roster health must not block the ASGI event loop."""

import asyncio
import threading
from typing import cast

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.application import local_duty_graph_health
from app.application.admin_control.protocols import ErrorPolicy
from app.fastapi_routes.admin_control.employees import LocalEmployees
from app.fastapi_routes.domains.misc import helpers


def _app() -> FastAPI:
    app = FastAPI()
    controller = LocalEmployees(errors=cast(ErrorPolicy, None))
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
