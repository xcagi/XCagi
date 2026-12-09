"""Tests for the MODstore order event webhook route (order_event_webhook)."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.fastapi_routes.order_event_webhook import router

_APP = FastAPI()
_APP.include_router(router)


def _client() -> TestClient:
    return TestClient(_APP)


def _envelope() -> dict:
    return {
        "id": "payment.paid:MOD123",
        "type": "payment.paid",
        "version": 1,
        "source": "modstore-python",
        "aggregate_id": "MOD123",
        "created_at": 1710000000,
        "data": {
            "out_trade_no": "MOD123",
            "user_id": 42,
            "subject": "企业版月费",
            "total_amount": "99.00",
            "order_kind": "plan",
        },
    }


class TestModstorePaymentWebhook:
    def test_success_returns_accepted(self) -> None:
        with patch(
            "app.fastapi_routes.order_event_webhook.ingest_paid_event",
            return_value={"accepted": True, "emitted": True, "out_trade_no": "MOD123"},
        ) as mock_ingest:
            resp = _client().post(
                "/api/xcmax/webhooks/modstore/payment",
                json=_envelope(),
                headers={"X-Modstore-Webhook-Id": "w1"},
            )
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is True
        assert body["data"]["out_trade_no"] == "MOD123"
        mock_ingest.assert_called_once()
        kwargs = mock_ingest.call_args.kwargs
        assert kwargs["event_id"] == "w1"

    def test_rejected_envelope_returns_400(self) -> None:
        with patch(
            "app.fastapi_routes.order_event_webhook.ingest_paid_event",
            return_value={"accepted": False, "reason": "invalid_signature"},
        ):
            resp = _client().post(
                "/api/xcmax/webhooks/modstore/payment",
                json=_envelope(),
                headers={"X-Modstore-Webhook-Signature": "sha256=bad"},
            )
        assert resp.status_code == 400
        body = resp.json()
        assert body["success"] is False
        assert body["reason"] == "invalid_signature"

    def test_headers_are_forwarded(self) -> None:
        with patch(
            "app.fastapi_routes.order_event_webhook.ingest_paid_event",
            return_value={"accepted": True},
        ) as mock_ingest:
            _client().post(
                "/api/xcmax/webhooks/modstore/payment",
                json=_envelope(),
                headers={
                    "X-Modstore-Webhook-Signature": "sha256=abc",
                    "X-Modstore-Webhook-Timestamp": "1710000000",
                    "X-Modstore-Webhook-Id": "w9",
                },
            )
        kwargs = mock_ingest.call_args.kwargs
        assert kwargs["hmac_signature"] == "sha256=abc"
        assert kwargs["timestamp"] == "1710000000"
        assert kwargs["event_id"] == "w9"
        assert kwargs["raw"] is not None

    def test_signed_delivery_writes_reconciliation(self, monkeypatch, tmp_path) -> None:
        from app.domain.shared_services.user_cs_pipeline import _pipeline_file

        secret = secrets.token_hex(32)
        monkeypatch.setenv("MODSTORE_ORDER_WEBHOOK_SECRET", secret)
        monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
        envelope = _envelope()
        order_ref = "LOCAL-" + secrets.token_hex(8)
        event_id = envelope["id"] = f"payment.paid:{order_ref}"
        envelope["aggregate_id"] = envelope["data"]["out_trade_no"] = order_ref
        raw = json.dumps(envelope).encode()
        timestamp = "1710000000"
        digest = hmac.new(
            secret.encode(), f"{timestamp}.{event_id}.".encode() + raw, hashlib.sha256
        ).hexdigest()
        from threading import Event

        from app.neuro_bus import bus as bus_module

        bus = bus_module.NeuroBus()
        monkeypatch.setattr(bus_module, "_neuro_bus", bus)
        delivered = Event()
        deliveries = []

        async def receive(event):
            deliveries.append(event.payload["out_trade_no"])
            delivered.set()

        bus.subscribe("order.paid", receive)
        headers = {
            "Content-Type": "application/json",
            "X-Modstore-Webhook-Id": event_id,
            "X-Modstore-Webhook-Timestamp": timestamp,
            "X-Modstore-Webhook-Signature": f"sha256={digest}",
        }
        path = "/api/xcmax/webhooks/modstore/payment"
        with _client() as client:
            outage = client.post(path, content=raw, headers=headers)
            assert outage.status_code == 503 and outage.json()["retryable"]
            assert not _pipeline_file(42).is_file()
            client.portal.call(bus.start)
            try:
                response = client.post(path, content=raw, headers=headers)
                assert delivered.wait(timeout=5) and deliveries == [order_ref]
            finally:
                client.portal.call(bus.stop)
            original = _pipeline_file(42).read_bytes()
            replay = client.post(path, content=raw, headers=headers)
            assert replay.status_code == 200 and replay.json()["data"]["deduped"]
            assert _pipeline_file(42).read_bytes() == original
        assert response.status_code == 200
        receipt_path = _pipeline_file(42)
        assert receipt_path.is_relative_to(tmp_path)
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))["reconciliation"]
        assert (receipt["order_ref"], receipt["amount_yuan"]) == (order_ref, "99.00")


def _deliver_in_worker(root, envelope, ready, start, results):
    import asyncio
    import os
    from pathlib import Path

    os.environ["XCAGI_DATA_DIR"] = str(root)
    from app.domain.shared_services.order_event_bridge import ingest_paid_event
    from app.neuro_bus.bus import get_neuro_bus

    async def run():
        bus = get_neuro_bus()

        delivered = asyncio.Event()

        async def received(event):
            with (Path(root) / "deliveries.log").open("a", encoding="utf-8") as handle:
                handle.write(event.payload["out_trade_no"] + "\n")
            delivered.set()

        bus.subscribe("order.paid", received)
        await bus.start()
        try:
            ready.put(True)
            assert start.wait(15)
            result = ingest_paid_event(envelope)
            if result.get("emitted") and not result.get("deduped"):
                await asyncio.wait_for(delivered.wait(), timeout=5)
            results.put(result)
        finally:
            await bus.stop()

    asyncio.run(run())


@pytest.mark.parametrize("workers", [2, 5])
def test_concurrent_order_redeliveries_survive_process_restart(tmp_path, monkeypatch, workers):
    import multiprocessing

    from app.domain.shared_services.order_event_bridge import ingest_paid_event
    from app.domain.shared_services.user_cs_pipeline import _pipeline_file

    ctx = multiprocessing.get_context("spawn")
    ready, results, start = ctx.Queue(), ctx.Queue(), ctx.Event()
    envelope = _envelope()
    processes = [
        ctx.Process(target=_deliver_in_worker, args=(tmp_path, envelope, ready, start, results))
        for _ in range(workers)
    ]
    try:
        for proc in processes:
            proc.start()
        for _ in processes:
            assert ready.get(timeout=20)
        start.set()
        receipts = [results.get(timeout=20) for _ in processes]
        for proc in processes:
            proc.join(10)
            assert proc.exitcode == 0
    finally:
        start.set()
        for proc in processes:
            if proc.is_alive():
                proc.terminate()
                proc.join(10)
        ready.close()
        results.close()
    assert sum(r["accepted"] and not r["deduped"] for r in receipts) == 1
    assert all(r["accepted"] or r["reason"] == "delivery_unknown" for r in receipts)
    assert (tmp_path / "deliveries.log").read_text().splitlines() == ["MOD123"]
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    original = _pipeline_file(42).read_bytes()
    assert ingest_paid_event(envelope)["deduped"]
    changed = dict(envelope, data={**envelope["data"], "total_amount": "11.50"})
    assert ingest_paid_event(changed)["reason"] == "event_identity_conflict"
    assert _pipeline_file(42).read_bytes() == original


def test_receipt_lock_does_not_block_independent_http(tmp_path, monkeypatch) -> None:
    import asyncio
    from threading import Event, Thread

    import httpx

    from app.desktop_runtime.desktop_runtime_paths import get_desktop_data_dir
    from app.domain.shared_services.user_cs_pipeline import _pipeline_file
    from app.fastapi_routes import order_event_webhook
    from app.neuro_bus import bus as bus_module
    from app.utils.process_lock import exclusive_file_lock

    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    secret = secrets.token_hex(32)
    monkeypatch.setenv("MODSTORE_ORDER_WEBHOOK_SECRET", secret)
    envelope = _envelope()
    event_id = envelope["id"]
    raw = json.dumps(envelope).encode()
    timestamp = "1710000000"
    digest = hmac.new(
        secret.encode(), f"{timestamp}.{event_id}.".encode() + raw, hashlib.sha256
    ).hexdigest()
    headers = {
        "Content-Type": "application/json",
        "X-Modstore-Webhook-Id": event_id,
        "X-Modstore-Webhook-Timestamp": timestamp,
        "X-Modstore-Webhook-Signature": f"sha256={digest}",
    }
    lock_path = get_desktop_data_dir() / "data" / "order_event_receipts.init.lock"
    held, entered, release, timed_out = (Event() for _ in range(4))
    original_ingest = order_event_webhook.ingest_paid_event

    def hold_lock():
        with exclusive_file_lock(lock_path, blocking=True, timeout=5, reject_symlink=True):
            held.set()
            if not release.wait(3):
                timed_out.set()

    def observed_ingest(*args, **kwargs):
        entered.set()
        return original_ingest(*args, **kwargs)

    monkeypatch.setattr(order_event_webhook, "ingest_paid_event", observed_ingest)
    bus = bus_module.NeuroBus()
    monkeypatch.setattr(bus_module, "_neuro_bus", bus)
    app = FastAPI()
    app.include_router(router)

    @app.get("/independent")
    async def independent():
        release.set()
        return {"ok": True}

    async def run():
        delivered = asyncio.Event()
        deliveries = []

        async def receive(event):
            deliveries.append(event.payload["out_trade_no"])
            delivered.set()

        bus.subscribe("order.paid", receive)
        await bus.start()
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                path = "/api/xcmax/webhooks/modstore/payment"
                post = asyncio.create_task(client.post(path, content=raw, headers=headers))
                try:
                    assert await asyncio.to_thread(entered.wait, 2)
                    assert (await client.get("/independent")).json() == {"ok": True}
                    assert (await post).status_code == 200
                finally:
                    release.set()
                    await post
                await asyncio.wait_for(delivered.wait(), timeout=5)
                assert deliveries == ["MOD123"]
                receipt_path = _pipeline_file(42)
                original = receipt_path.read_bytes()
                replay = await client.post(path, content=raw, headers=headers)
                assert replay.status_code == 200 and replay.json()["data"]["deduped"]
                assert receipt_path.read_bytes() == original
        finally:
            await bus.stop()

    holder = Thread(target=hold_lock)
    holder.start()
    try:
        assert held.wait(2)
        asyncio.run(run())
    finally:
        release.set()
        holder.join(6)
    assert not holder.is_alive()
    assert not timed_out.is_set()
