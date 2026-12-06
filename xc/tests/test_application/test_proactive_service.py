"""Proactive events dedupe, persist and fan out without duplicating alerts."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app.application.proactive.service import (
    DEDUPE_WINDOW_SECONDS,
    ProactiveEvent,
    ProactiveService,
    apprise_sender,
    in_app_sender,
)


def event(**overrides):
    base = {"kind": "inventory_low", "title": "库存不足", "detail": "华东仓低于安全线"}
    base.update(overrides)
    return ProactiveEvent(**base)


def test_duplicate_event_is_deduped_within_window(tmp_path):
    now = 1000.0
    service = ProactiveService(tmp_path, tenant_id="a", clock=lambda: now)
    first = service.publish(event())
    second = service.publish(event())
    assert first["deduped"] is False
    assert second["deduped"] is True
    assert len(service.recent()) == 1


def test_event_is_republished_after_window(tmp_path):
    clock = {"now": 1000.0}
    service = ProactiveService(tmp_path, tenant_id="a", clock=lambda: clock["now"])
    service.publish(event())
    clock["now"] += DEDUPE_WINDOW_SECONDS + 1
    again = service.publish(event())
    assert again["deduped"] is False
    assert len(service.recent()) == 2


def test_channel_failure_keeps_event_and_reports_error(tmp_path):
    def broken(_event):
        raise RuntimeError("渠道不可用")

    service = ProactiveService(tmp_path, tenant_id="a", senders=[broken])
    result = service.publish(event())
    assert result["ok"] is False and result["stored"] is True
    assert "RuntimeError" in result["errors"][0]
    assert len(service.recent()) == 1


def test_successful_senders_are_recorded(tmp_path):
    seen = []
    result = ProactiveService(tmp_path, tenant_id="a", senders=[seen.append]).publish(event())
    assert result["delivered"] == ["append"]
    assert seen[0].title == "库存不足"


def test_apprise_sender_is_noop_without_urls(monkeypatch):
    monkeypatch.delenv("PROACTIVE_APPRISE_URLS", raising=False)
    assert apprise_sender()(event()) is False  # must not import apprise or raise


@pytest.mark.parametrize("socket_status", ["offline", "broken", "online"])
def test_in_app_sender_reports_only_successful_socket_sends(monkeypatch, socket_status):
    from app.infrastructure.im import ws_hub

    hub = ws_hub.ImWsHub()
    socket = AsyncMock()
    if socket_status == "broken":
        socket.send_text.side_effect = ConnectionError("disconnected")
    if socket_status != "offline":
        hub._connections[7].add(socket)
    monkeypatch.setattr(ws_hub, "im_ws_hub", hub)

    assert in_app_sender(event()) is False
    assert in_app_sender(event(user_ids=(7, 7))) is (socket_status == "online")
    if socket_status == "online":
        socket.send_text.assert_awaited_once()
        assert json.loads(socket.send_text.call_args.args[0])["type"] == "proactive"
    elif socket_status == "broken":
        assert hub.connected_user_ids() == set()


def test_failed_channels_retry_without_repeating_success_or_persistence(tmp_path):
    delivered, attempts = [], []

    def flaky(message):
        attempts.append(message.event_id)
        if len(attempts) == 1:
            raise RuntimeError("temporary failure")

    service = ProactiveService(tmp_path, tenant_id="a", senders=[delivered.append, flaky])
    first = service.publish(event())
    second = service.publish(event())
    assert first["ok"] is False and second["ok"] is True
    assert second["deduped"] is True
    assert first["event_id"] == second["event_id"]
    assert len(delivered) == len(service.recent()) == 1
    assert len(attempts) == 2


def test_dedupe_and_reads_are_scoped_to_tenant_recipient_and_event_content(tmp_path):
    service = ProactiveService(tmp_path, tenant_id="a")
    service.publish(event(user_ids=(1,)))
    assert service.publish(event(user_ids=(2,)))["deduped"] is False
    assert service.publish(event(user_ids=(1,), detail="另一仓库"))["deduped"] is False
    assert service.recent() == []
    assert len(service.recent(user_id=1)) == 2
    assert len(service.recent(user_id=2)) == 1
    other = ProactiveService(tmp_path, tenant_id="b")
    assert other.recent(user_id=1) == []
    assert other.publish(event(user_ids=(1,)))["deduped"] is False


def test_interrupted_channel_is_not_blindly_resent(tmp_path):
    service = ProactiveService(tmp_path, tenant_id="a")
    first = service.publish(event())
    with sqlite3.connect(service._root / "outbox.sqlite3") as db:
        db.execute(
            "INSERT INTO deliveries VALUES (?, ?, ?)", (first["event_id"], "0:append", "inflight")
        )
    delivered = []
    retry = ProactiveService(tmp_path, tenant_id="a", senders=[delivered.append]).publish(event())
    assert retry["ok"] is False
    assert "未知" in retry["errors"][0]
    assert delivered == []


def test_missing_channel_is_skipped_not_delivered(tmp_path, monkeypatch):
    monkeypatch.delenv("PROACTIVE_APPRISE_URLS", raising=False)
    result = ProactiveService(tmp_path, tenant_id="a", senders=[apprise_sender()]).publish(event())
    assert result["stored"] and result["skipped"] == ["send"]
    assert result["delivered"] == []


def test_concurrent_processes_store_and_deliver_once(tmp_path):
    code = """
from pathlib import Path
import json, sys
from app.application.proactive.service import ProactiveEvent, ProactiveService
root=Path(sys.argv[1])
def record(event):
    with (root/'receipts').open('a') as stream:
        stream.write(event.event_id+'\\n')
print(json.dumps(ProactiveService(root, tenant_id='a', senders=[record]).publish(ProactiveEvent(kind='low',title='stock'))))
"""
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[2]))
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", code, str(tmp_path)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(3)
    ]
    outputs = [process.communicate(timeout=30) for process in processes]
    assert [process.returncode for process in processes] == [0, 0, 0], outputs
    results = [json.loads(stdout) for stdout, _ in outputs]
    assert sum(not row["deduped"] for row in results) == 1
    assert len((tmp_path / "receipts").read_text().splitlines()) == 1



def test_partial_in_app_delivery_retries_only_offline_recipient(tmp_path, monkeypatch):
    from app.infrastructure.im import ws_hub

    hub = ws_hub.ImWsHub()
    first, second = AsyncMock(), AsyncMock()
    hub._connections[7].add(first)
    monkeypatch.setattr(ws_hub, "im_ws_hub", hub)
    service = ProactiveService(tmp_path, tenant_id="a", senders=[in_app_sender])
    original = service.publish(event(user_ids=(7, 8)))
    assert original["delivered"] == []
    assert original["skipped"] == ["in_app_sender"]
    hub._connections[8].add(second)
    resumed = ProactiveService(tmp_path, tenant_id="a", senders=[in_app_sender]).publish(
        event(user_ids=(7, 8))
    )
    assert resumed["event_id"] == original["event_id"]
    assert resumed["delivered"] == ["in_app_sender"]
    first.send_text.assert_awaited_once()
    second.send_text.assert_awaited_once()


def test_reordered_channels_keep_original_delivery_identity(tmp_path):
    delivered_a, delivered_b = [], []

    def first(message):
        delivered_a.append(message.event_id)

    def second(message):
        delivered_b.append(message.event_id)

    original = ProactiveService(tmp_path, tenant_id="a", senders=[first, second]).publish(event())
    replay = ProactiveService(tmp_path, tenant_id="a", senders=[second, first]).publish(event())
    assert original["event_id"] == replay["event_id"]
    assert delivered_a == delivered_b == [original["event_id"]]


def test_legacy_indexed_channel_receipt_survives_reordering(tmp_path):
    service = ProactiveService(tmp_path, tenant_id="a")
    first = service.publish(event())
    with sqlite3.connect(service._root / "outbox.sqlite3") as db:
        db.execute(
            "INSERT INTO deliveries VALUES (?, ?, ?)", (first["event_id"], "9:append", "delivered")
        )
    seen = []
    retry = ProactiveService(tmp_path, tenant_id="a", senders=[seen.append]).publish(event())
    assert retry["delivered"] == ["append"] and not seen


def test_duplicate_channel_names_require_stable_explicit_ids(tmp_path):
    with pytest.raises(ValueError, match="channel_ids"):
        ProactiveService(tmp_path, tenant_id="a", senders=[lambda _: True, lambda _: True])


def test_exact_event_id_replay_outside_window_preserves_receipt(tmp_path):
    clock = {"now": 1000.0}
    seen = []
    original = event(event_id="stable-original", user_ids=(7,))
    service = ProactiveService(tmp_path, tenant_id="a", senders=[seen.append],
                               clock=lambda: clock["now"])
    assert service.publish(original)["delivered"] == ["append"]
    clock["now"] += DEDUPE_WINDOW_SECONDS + 1
    replay = service.publish(original)
    assert replay["deduped"] and replay["event_id"] == original.event_id
    assert len(seen) == 1
    with pytest.raises(ValueError):
        service.publish(event(event_id=original.event_id, user_ids=(8,)))


def test_sender_reorder_and_legacy_receipt_do_not_repeat_delivery(tmp_path):
    attempts = []

    def first(message):
        attempts.append(("first", message.event_id))

    def second(message):
        attempts.append(("second", message.event_id))

    original = event()
    service = ProactiveService(tmp_path, tenant_id="a")
    service.publish(original)
    with sqlite3.connect(service._root / "outbox.sqlite3") as db:
        db.execute("INSERT INTO deliveries VALUES (?, ?, ?)",
                   (original.event_id, "0:first", "delivered"))
    ProactiveService(tmp_path, tenant_id="a", senders=[second, first]).publish(original)
    ProactiveService(tmp_path, tenant_id="a", senders=[first, second]).publish(original)
    assert attempts == [("second", original.event_id)]


def test_independent_outbox_consumer_claims_only_targeted_pending_event(tmp_path, monkeypatch):
    from app.infrastructure.im import ws_hub

    monkeypatch.setattr(ws_hub, "im_ws_hub", ws_hub.ImWsHub())
    producer = ProactiveService(tmp_path, tenant_id="a", senders=[in_app_sender])
    original = producer.publish(event(user_ids=(7, 8)))
    assert original["skipped"] == ["in_app_sender"]
    host = ProactiveService(tmp_path, tenant_id="a")
    other = ProactiveService(tmp_path, tenant_id="b")
    assert host.claim_in_app(9) is None
    assert other.claim_in_app(7) is None
    claimed = host.claim_in_app(7)
    assert claimed["event_id"] == original["event_id"] and claimed["user_ids"] == [7]
    assert host.claim_in_app(7) is None  # durable inflight fences another process
    host.finish_in_app(claimed["event_id"], 7, delivered=True)
    assert host.claim_in_app(7) is None
    second = host.claim_in_app(8)
    assert second["user_ids"] == [8]
    host.finish_in_app(second["event_id"], 8, delivered=True)
    assert producer.publish(event(user_ids=(7, 8)))["delivered"] == ["in_app_sender"]


def test_socket_host_recovers_unattempted_recipients_after_producer_exit(tmp_path):
    code = """
import os
import sys
from pathlib import Path
from app.application.proactive.service import ProactiveEvent, ProactiveService, in_app_sender

def stop_before_socket_delivery(event):
    os._exit(19)

producer = ProactiveService(Path(sys.argv[1]), tenant_id="a",
                            senders=[stop_before_socket_delivery, in_app_sender])
producer.publish(ProactiveEvent(kind="review", title="待复核", event_id="original",
                                user_ids=(7, 8, 7)))
"""
    host = ProactiveService(tmp_path, tenant_id="a")
    host.publish(event(event_id="storage-only", user_ids=(7,)))
    producer = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path)],
        env=dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[2])),
        capture_output=True, text=True, timeout=30,
    )
    assert producer.returncode == 19, producer.stderr
    assert [row["event_id"] for row in host.recent(user_id=7)] == ["storage-only", "original"]
    assert host.claim_in_app(9) is None
    assert ProactiveService(tmp_path, tenant_id="b").claim_in_app(7) is None
    for user_id in (7, 8):
        claimed = host.claim_in_app(user_id)
        assert claimed is not None
        assert (claimed["event_id"], claimed["user_ids"]) == ("original", [user_id])
        assert host.claim_in_app(user_id) is None
        host.finish_in_app("original", user_id, delivered=True)
        assert host.claim_in_app(user_id) is None


def test_authenticated_socket_host_drains_producer_outbox(tmp_path, monkeypatch):
    import asyncio

    from app.fastapi_routes import im_websocket_route as route
    from app.infrastructure.im import ws_hub

    monkeypatch.setattr(ws_hub, "im_ws_hub", ws_hub.ImWsHub())
    monkeypatch.setenv("MODSTORE_RUNTIME_DIR", str(tmp_path))
    producer = ProactiveService(tenant_id="a", senders=[in_app_sender])
    original = producer.publish(event(user_ids=(7,)))
    socket = AsyncMock()
    monkeypatch.setattr(route, "_proactive_tenant", lambda ws, uid: "b")
    asyncio.run(route._drain_proactive(socket, 7))
    socket.send_json.assert_not_awaited()
    monkeypatch.setattr(route, "_proactive_tenant", lambda ws, uid: "a")
    asyncio.run(route._drain_proactive(socket, 7))
    asyncio.run(route._drain_proactive(socket, 7))
    socket.send_json.assert_awaited_once()
    assert socket.send_json.call_args.args[0]["event_id"] == original["event_id"]

@pytest.mark.parametrize("prior, should_claim", [("delivered", False), ("inflight", False), ("skipped", True)])
def test_outbox_host_recognizes_preexisting_hashed_recipient_receipts(tmp_path, prior, should_claim):
    service = ProactiveService(tmp_path, tenant_id="a")
    original = service.publish(event(user_ids=(7,)))
    prefix = "v2:" + hashlib.sha256(b"in_app_sender").hexdigest()
    with sqlite3.connect(service._root / "outbox.sqlite3") as db:
        db.execute("INSERT INTO deliveries VALUES (?, ?, ?)", (original["event_id"], prefix + ":7", prior))
    claim = service.claim_in_app(7)
    assert bool(claim) is should_claim
    if claim:
        service.finish_in_app(original["event_id"], 7, delivered=True)
        assert service.claim_in_app(7) is None


@pytest.mark.parametrize("key_format", ["indexed", "hashed", "named", "mixed"])
@pytest.mark.parametrize("prior", ["failed", "unknown", "skipped"])
def test_group_replay_respects_historical_aggregate_receipt(tmp_path, monkeypatch, key_format, prior):
    from app.infrastructure.im import ws_hub

    original = event(user_ids=(7, 8))
    outbox = ProactiveService(tmp_path, tenant_id="a")
    outbox.publish(original)
    channel = {
        "indexed": "0:in_app_sender",
        "hashed": "v2:" + hashlib.sha256(b"in_app_sender").hexdigest(),
        "named": "v2:in_app_sender",
        "mixed": "7:in_app_sender",
    }[key_format]
    with sqlite3.connect(outbox._root / "outbox.sqlite3") as db:
        db.execute("INSERT INTO deliveries VALUES (?, ?, ?)", (original.event_id, channel, prior))

        if key_format == "mixed":
            db.execute(
                "INSERT INTO deliveries VALUES (?, ?, ?)",
                (original.event_id, "v2:in_app_sender", "skipped"),
            )

    hub = ws_hub.ImWsHub()
    sockets = {uid: AsyncMock() for uid in original.user_ids}
    for uid, socket in sockets.items():
        hub._connections[uid].add(socket)
    monkeypatch.setattr(ws_hub, "im_ws_hub", hub)
    for _ in range(2):
        reopened = ProactiveService(tmp_path, tenant_id="a", senders=[in_app_sender])
        result = reopened.publish(original)
        assert result["deduped"] and result["event_id"] == original.event_id
        if prior != "skipped":
            assert not result["ok"] and result["errors"] and not result["delivered"]
        else:
            assert result["ok"] and result["delivered"] == ["in_app_sender"]
    for uid, socket in sockets.items():
        if prior != "skipped":
            socket.send_text.assert_not_awaited()
            assert reopened.claim_in_app(uid) is None
        else:
            socket.send_text.assert_awaited_once()
            assert json.loads(socket.send_text.call_args.args[0])["user_ids"] == [uid]
    with sqlite3.connect(outbox._root / "outbox.sqlite3") as db:
        assert db.execute(
            "SELECT status FROM deliveries WHERE event_id = ? AND channel = ?",
            (original.event_id, channel),
        ).fetchone() == (prior,)
