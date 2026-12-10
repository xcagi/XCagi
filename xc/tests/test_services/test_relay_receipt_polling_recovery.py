from __future__ import annotations

import base64
import json
import logging
import threading
from unittest.mock import Mock

import httpx
import pytest

from app.application.desktop_relay import e2ee
from app.application.desktop_relay.polling import RelayTaskDelivery

_SEALED_RESULT = e2ee.seal_result({"ok": True}, b"x" * 32)


def receipt(**changes):
    return {
        "owner": 7,
        "state": "pending",
        "created_at": 100,
        "status": "completed",
        "result": dict(_SEALED_RESULT),
        **changes,
    }


def delivery_for(tmp_path, monkeypatch, rows, *, updated_rows=..., status=200):
    config = tmp_path / "binding.json"
    config.write_text(
        json.dumps({
            "relay_id": "relay",
            "desktop_token": "synthetic",
            "pending_result_receipts": rows,
        }),
        encoding="utf-8",
    )
    posts = []

    def read():
        return json.loads(config.read_text(encoding="utf-8"))

    def handler(request):
        posts.append(json.loads(request.content))
        if updated_rows is not ...:
            changed = read()
            changed["pending_result_receipts"] = updated_rows
            config.write_text(json.dumps(changed), encoding="utf-8")
        return httpx.Response(
            status,
            json={"data": {
                "desktop": {"status": "paired", "relay_id": "relay"},
                "tasks": [{"task_id": "bad"}, {"task_id": "new"}],
            }},
        )

    ports = Mock()
    ports.read_config.side_effect = read
    ports.base_url.return_value = "https://relay.invalid"
    ports.api_url.side_effect = lambda path, base: base + path
    ports.state_lock.return_value = threading.Lock()
    ports.inflight_lock.return_value = threading.Lock()
    ports.inflight.return_value = set()
    ports.max_concurrent.return_value = 2
    ports.stop_signal.return_value = threading.Event()
    ports.now.return_value = 1000
    ports.timeout.return_value = 30
    ports.http_client.side_effect = lambda _: httpx.Client(
        transport=httpx.MockTransport(handler), trust_env=False
    )
    ports.update_config.side_effect = lambda *_: read()
    ports.update_receipt.return_value = True
    ports.update_receipts.side_effect = lambda _, changes: set(changes)
    delivery = RelayTaskDelivery(ports, logging.getLogger(__name__))
    monkeypatch.setattr(delivery, "_submit", Mock())
    monkeypatch.setattr(delivery, "_deliver_receipt", Mock())
    monkeypatch.setattr(delivery, "_stop_receipt", Mock())
    return delivery, posts, read


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {},
        receipt(created_at="bad"),
        receipt(last_attempt=[]),
        receipt(owner=True),
        receipt(status=1),
        receipt(result={"plaintext": "not a sealed result"}),
        receipt(result={**_SEALED_RESULT, "nonce": "synthetic-nonce"}),
        receipt(result={**_SEALED_RESULT, "ct": "synthetic-ciphertext"}),
        receipt(result={**_SEALED_RESULT, "nonce": base64.b64encode(b"x" * 11).decode()}),
        receipt(result={**_SEALED_RESULT, "ct": base64.b64encode(b"x" * 15).decode()}),
        receipt(created_at=float("inf")),
        receipt(state=[]),
    ],
)
def test_malformed_row_preserved_without_replaying(tmp_path, monkeypatch, bad):
    delivery, posts, read = delivery_for(
        tmp_path, monkeypatch, {"bad": bad, "good": receipt()}
    )
    delivery.poll_once()
    delivery.poll_once()
    assert [post["max_tasks"] for post in posts] == [2, 2]
    assert [call.args[1] for call in delivery._submit.call_args_list] == ["new", "new"]
    assert [call.args[1] for call in delivery._deliver_receipt.call_args_list] == ["good", "good"]
    assert [call.args[1] for call in delivery.ports.update_receipt.call_args_list] == ["good", "good"]
    assert read()["pending_result_receipts"]["bad"] == bad
    delivery._stop_receipt.assert_not_called()


@pytest.mark.parametrize("rows", [[], ["bad"], 1, "bad", False])
def test_invalid_queue_renews_only(tmp_path, monkeypatch, rows):
    delivery, posts, read = delivery_for(tmp_path, monkeypatch, rows)
    delivery.poll_once()
    assert posts[0]["max_tasks"] == 0
    assert read()["pending_result_receipts"] == rows
    delivery._submit.assert_not_called()
    delivery.ports.update_receipt.assert_not_called()


def test_queue_corrupted_during_poll_blocks_returned_tasks(tmp_path, monkeypatch):
    delivery, posts, read = delivery_for(tmp_path, monkeypatch, {}, updated_rows=["bad"])
    delivery.poll_once()
    assert posts[0]["max_tasks"] == 2
    assert read()["pending_result_receipts"] == ["bad"]
    delivery._submit.assert_not_called()
    delivery._deliver_receipt.assert_not_called()


def test_binding_failure_keeps_bad_row(tmp_path, monkeypatch):
    delivery, posts, read = delivery_for(
        tmp_path, monkeypatch, {"bad": None, "good": receipt()}, status=404
    )
    delivery.poll_once()
    assert len(posts) == 1
    stopped = receipt(state="binding_unavailable")
    stopped.pop("result")
    assert delivery.ports.update_receipts.call_args.args[1] == {
        "good": (receipt(), stopped)
    }
    assert read()["pending_result_receipts"]["bad"] is None
    delivery._submit.assert_not_called()


def test_null_queue_preserves_existing_compatibility(tmp_path, monkeypatch):
    delivery, posts, _ = delivery_for(tmp_path, monkeypatch, None)
    delivery.poll_once()
    assert posts[0]["max_tasks"] == 2
    assert [call.args[1] for call in delivery._submit.call_args_list] == ["bad", "new"]


def test_expired_receipts_stop_in_one_batch_before_poll(tmp_path, monkeypatch):
    old = receipt(created_at=0)
    rows = {str(i): old for i in range(300)}
    delivery, posts, _ = delivery_for(tmp_path, monkeypatch, rows)
    delivery.ports.now.return_value = 86400
    monkeypatch.setenv("XCAGI_RELAY_RETENTION_HOURS", "24")
    stopped = {key: value for key, value in old.items() if key != "result"}
    stopped["state"] = "expired"

    def persist_before_poll(_, changes):
        assert not posts
        assert changes == dict.fromkeys(rows, (old, stopped))
        return set(changes)

    delivery.ports.update_receipts.side_effect = persist_before_poll
    delivery.poll_once()
    delivery.ports.update_receipts.assert_called_once()
    assert len(posts) == 1


@pytest.mark.parametrize("cas_ok", [True, False])
def test_updated_validation_allows_worker_change_and_rechecks_inflight(tmp_path, monkeypatch, cas_ok):
    updated = {
        "claimed": receipt(last_attempt=1),
        "released": receipt(last_attempt=2),
        "later": receipt(last_attempt=3),
        "mismatch": receipt(state="receipt_mismatch"),
        "broken": receipt(result={**_SEALED_RESULT, "ct": "invalid"}),
    }
    delivery, _, _ = delivery_for(tmp_path, monkeypatch, {}, updated_rows=updated)
    ports = delivery.ports
    lock = ports.inflight_lock()
    inflight = ports.inflight()
    inflight.add("released")
    ports.update_receipt.return_value = cas_ok
    validate = delivery._valid_receipts
    changed = threading.Event()

    def live_inflight():
        assert lock.locked()
        return inflight

    ports.inflight.side_effect = live_inflight

    def validate_snapshot(rows):
        if rows:
            assert not lock.locked()

            def change_worker():
                delivery._release("released")
                with lock:
                    inflight.add("claimed")
                changed.set()

            worker = threading.Thread(target=change_worker)
            worker.start()
            worker.join(timeout=2)
            assert changed.is_set()
        return validate(rows)

    monkeypatch.setattr(delivery, "_valid_receipts", validate_snapshot)
    delivery.poll_once()
    assert changed.is_set()
    ports.update_receipt.assert_called_once()
    assert ports.update_receipt.call_args.args[1:3] == ("released", updated["released"])
    assert ports.update_receipt.call_args.args[3]["last_attempt"] == 1000
    if cas_ok:
        delivery._deliver_receipt.assert_called_once()
        assert delivery._deliver_receipt.call_args.args[1] == "released"
    else:
        delivery._deliver_receipt.assert_not_called()
