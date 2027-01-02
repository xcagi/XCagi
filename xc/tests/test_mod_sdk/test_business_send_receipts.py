"""Original Mod ASGI routes with synthetic outbound receipts and local customer records."""

import socket
import subprocess
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app.domain.shared_services import user_cs_change_request as changes
from app.domain.shared_services import user_cs_pipeline as pipelines
from app.mod_sdk import host_services as host
from .test_customer_service_bridge_routes import bridge_app as bridge_app

PREFIX = "/api/mod/xcagi-customer-service-bridge/user-cs/"
CONTACT = "合成客户甲"
UID = 910011
SENT = {"success": True, "status": "sent", "message_sent": True}
QUEUE = {**SENT, "queued": True, "id": "synthetic-queue-1"}


@pytest.fixture
def mailbox(tmp_path, monkeypatch, bridge_app):
    def offline(*args, **kwargs):
        pytest.fail("External I/O forbidden")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(subprocess, "Popen", offline)
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(pipelines, "_pipeline_roots", lambda: [tmp_path / "pipelines"])
    monkeypatch.setattr(changes, "_pipeline_roots", pipelines._pipeline_roots)
    (tmp_path / "pipelines").mkdir()
    monkeypatch.setattr(host, "_primary_contact_name", lambda _: CONTACT)
    sender = Mock(spec=["send_wechat_message"])
    monkeypatch.setattr(host, "get_desktop_automation_service", lambda: sender)
    with TestClient(bridge_app) as client:

        def post(route="wechat/send", **extra):
            body = {"market_user_id": UID, "contact_name": CONTACT, "message": "合成消息"}
            response = client.post(PREFIX + route, json={**body, **extra})
            assert response.status_code == 200, response.text
            return response.json()

        yield post, sender.send_wechat_message


@pytest.mark.parametrize("kind", ["message", "progress", "change"])
def test_repeated_queue_receipt_is_not_a_business_send(mailbox, kind):
    post, send = mailbox
    route = "wechat/send"
    if kind == "progress":
        route = "delivery/notify-progress"
    if kind == "change":
        ticket = changes.create_change_request(UID, change_type="bug_fix", title="合成工单")
        route = f"change-requests/{ticket['id']}/notify-wechat"
    send.return_value = QUEUE
    first, second = post(route), post(route)
    saved = pipelines.load_pipeline(UID)
    assert (send.call_count, first["success"], saved["stage"]) == (1, False, "idle")
    for result in (first, second):
        assert result["delivery_state"] == "queued" and result["retryable"] is False
        receipt = result["data"].get("send_result", result["data"])
        assert receipt["id"] == QUEUE["id"] and receipt["message_sent"] is False
    assert not (saved.get("delivery") or {}).get("last_progress_notice_at")
    if kind == "change":
        assert not changes.list_change_requests(UID)[0].get("wechat_notified_at")


@pytest.mark.parametrize(
    ("receipt", "state"),
    [
        ({"success": True}, "accepted"),
        ({"success": True, "message_sent": True}, "unknown"),
        ({**SENT, "status": "accepted"}, "accepted"),
        ({**SENT, "status": "queued", "request_id": "sample-1"}, "queued"),
        ({**SENT, "status": "clicked"}, "unknown"),
        ({**SENT, "timed_out": True}, "unknown"),
        ({**SENT, "queued": True}, "unknown"),
        ({**SENT, "execution_state": "pending", "status": "sent", "id": "pending-1"}, "unknown"),
        ({**SENT, "status": "sent", "outcome": "unknown"}, "unknown"),
        ({**SENT, "clicked": True}, "unknown"),
        ({**SENT, "delivery_state": "clicked"}, "unknown"),
        ({**SENT, "execution": {"status": "failed"}}, "unknown"),
        ({**SENT, "execution": {"committed": False}}, "unknown"),
        ({**SENT, "data": {"queued": True}}, "unknown"),
        ({**SENT, "data": {"message_sent": False}}, "unknown"),
        ({**SENT, "contact": "合成客户乙"}, "unknown"),
        ({**SENT, "data": {"timed_out": True}}, "unknown"),
        ({**SENT, "queued": "false"}, "unknown"),
        ({**SENT, "recipient_confirmed": True, "readback_verified": True}, "sent"),
        ({**SENT, "requires_reconciliation": True}, "unknown"),
        (
            {
                "success": False,
                "message_sent": False,
                "timed_out": True,
                "execution": {"outcome": "not_executed", "committed": False},
            },
            "unknown",
        ),
        (TimeoutError(), "unknown"),
        (None, "unknown"),
        (SENT, "sent"),
    ],
)
def test_original_outcome_survives_retry(mailbox, receipt, state):
    post, send = mailbox
    if isinstance(receipt, Exception):
        send.side_effect = receipt
    else:
        send.return_value = receipt
    first, second = post(), post()
    assert send.call_count == 1
    for result in (first, second):
        assert result["delivery_state"] == state
        assert result["success"] is (state == "sent")
        assert result["data"]["recipient_confirmed"] is False
        assert result["data"]["readback_verified"] is False
    assert pipelines.load_pipeline(UID)["stage"] == ("connected" if state == "sent" else "idle")


def test_inflight_claim_and_customer_isolation(mailbox):
    post, send = mailbox
    started, release = Event(), Event()

    def delayed(*_):
        started.set()
        assert release.wait(5)
        return QUEUE

    send.side_effect = delayed
    with ThreadPoolExecutor() as pool:
        original = pool.submit(post, "delivery/notify-progress")
        try:
            assert started.wait(5)
            assert post("delivery/notify-progress")["delivery_state"] == "submitting"
            doc = pipelines.load_pipeline(UID)
            doc["stage"] = "quoted"
            pipelines.save_pipeline(doc)
        finally:
            release.set()
        assert original.result()["delivery_state"] == "queued"
    assert send.call_count == 1
    assert pipelines.load_pipeline(UID)["stage"] == "quoted"
    post("delivery/notify-progress", market_user_id=UID + 1)
    assert send.call_count == 2


@pytest.mark.parametrize(
    ("alter", "state"),
    [
        ({}, "confirmed"),
        ({"confirmation": {"reply_to": "other"}}, "readback"),
        ({"confirmation": {"direction": "outbound"}}, "readback"),
        ({"confirmation": {"confirmed": "true"}}, "readback"),
        ({"confirmation": {"contact": "合成客户乙"}}, "readback"),
        ({"readback": {"text": "其他消息"}}, "sent"),
        ({"readback": {"direction": "inbound"}}, "sent"),
        ({"readback": {"message_id": "other"}}, "sent"),
        ({"readback": {"market_user_id": UID + 1}}, "sent"),
    ],
)
def test_evidence_must_match_the_original_message(mailbox, alter, state):
    post, send = mailbox
    identity = {"contact": CONTACT, "market_user_id": UID}
    receipt = {
        **SENT,
        "message_id": "out-1",
        "recipient_confirmed": True,
        "readback": {**identity, "direction": "outbound", "message_id": "out-1", "text": "合成消息"},
        "confirmation": {
            **identity,
            "direction": "inbound",
            "message_id": "in-1",
            "reply_to": "out-1",
            "confirmed": True,
        },
    }
    for key, edits in alter.items():
        receipt[key].update(edits)
    send.return_value = receipt
    result = post()
    assert result["delivery_state"] == state
    assert result["data"]["readback_verified"] is (state != "sent")
    assert result["data"]["recipient_confirmed"] is (state == "confirmed")
    assert post()["delivery_state"] == state and send.call_count == 1


def test_refusal_and_changed_business_request(mailbox):
    post, send = mailbox
    send.side_effect = [
        {
            "success": False,
            "status": "rejected",
            "message_sent": False,
            "execution": {"outcome": "not_executed", "committed": False},
        },
        QUEUE,
        SENT,
        SENT,
    ]
    assert post()["delivery_state"] == "rejected"
    assert post()["delivery_state"] == "queued"
    assert post(contact_name="合成客户乙")["delivery_state"] == "sent"
    assert post(message="更新后的合成消息")["delivery_state"] == "sent"
    assert post()["delivery_state"] == "queued"
    assert send.call_count == 4


def test_progress_receipt_preserves_concurrent_updates(mailbox):
    post, send = mailbox

    def reply(*_):
        doc = pipelines.load_pipeline(UID)
        doc["delivery"] = {"status": "in_progress"}
        doc["stage"] = "delivering"
        pipelines.save_pipeline(doc)
        return SENT

    send.side_effect = reply
    assert post("delivery/notify-progress")["success"]
    doc = pipelines.load_pipeline(UID)
    assert doc["stage"] == "delivering"
    assert doc["delivery"]["status"] == "in_progress"
    assert doc["delivery"]["last_progress_notice_at"]


def test_desktop_denial_then_authorized_retry_and_revoke(mailbox, monkeypatch, tmp_path):
    import json
    from app.application import wechat_reception as queue

    post, _ = mailbox
    monkeypatch.setattr(host, "get_desktop_automation_service", queue.DesktopQueueWeChatSender)
    path = pipelines._pipeline_file(UID)
    allow = tmp_path / "wechat-allowlist.json"
    for names in ([], [CONTACT[:-1]], [CONTACT + "分组"], [CONTACT, CONTACT]):
        allow.write_text(json.dumps(names))
        rejected = post()
        assert rejected["delivery_state"] == "rejected" and rejected["error"] == rejected["data"]["error"]
        assert rejected["error"] and not rejected["replayed"] and not rejected["reconciliation_required"]
        assert not path.exists() and not queue._load_active_outbox()
    allow.write_text(json.dumps([CONTACT]))
    first = post()
    assert first["delivery_state"] == "queued" and not first["data"]["message_sent"]
    allow.write_text("[]")
    again = post()
    assert again["replayed"] and again["data"]["id"] == first["data"]["id"]
    assert again["delivery_state"] == "unknown" and again["reconciliation_required"]
    allow.write_text(json.dumps([CONTACT]))
    assert post()["delivery_state"] == "unknown" and queue.claim_wechat_active("synthetic-host") is None
    assert len(queue._load_active_outbox()) == 1 and pipelines.load_pipeline(UID)["stage"] == "idle"


def test_failed_channel_keeps_original_reason_and_never_resubmits(mailbox):
    post, send = mailbox
    send.return_value = {"success": False, "message_sent": False, "error": "合成通道响应中断"}
    for response in (post(), post()):
        assert response["delivery_state"] == "unknown" and response["reconciliation_required"]
        assert response["error"] == response["data"]["error"] == send.return_value["error"]
    assert send.call_count == 1 and pipelines.load_pipeline(UID)["stage"] == "idle"
