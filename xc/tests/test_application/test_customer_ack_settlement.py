"""Offline customer routes with the real desktop queue and synthetic reports only."""

import asyncio
import json
from unittest.mock import Mock

import pytest
from app.application import wechat_reception as queue
from app.domain.shared_services import contract_lifecycle
from app.domain.shared_services import user_cs_change_request as changes
from app.domain.shared_services import user_cs_pipeline as pipes
from app.domain.shared_services import wechat_delivery as delivery
from app.mod_sdk import host_services
from fastapi.testclient import TestClient
from tests.test_mod_sdk.test_customer_service_bridge_routes import (
    bridge_app as bridge_app,
)

from tests.test_application.outbox_fixture import claim, report

UID = 801305
CONTACT = "合成客户甲"
BASE = "/api/mod/xcagi-customer-service-bridge/user-cs/"


@pytest.fixture
def desk(bridge_app, tmp_path, monkeypatch):
    root = tmp_path / "pipeline"
    root.mkdir()
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(pipes, "_pipeline_roots", lambda: [root])
    monkeypatch.setattr(changes, "_pipeline_roots", pipes._pipeline_roots)
    monkeypatch.setattr(delivery, "get_wechat_sender", queue.DesktopQueueWeChatSender)
    monkeypatch.setattr(host_services, "get_desktop_automation_service", queue.DesktopQueueWeChatSender)
    (tmp_path / "wechat-allowlist.json").write_text(json.dumps([CONTACT]))
    pipes.save_pipeline(
        {
            "market_user_id": UID,
            "stage": "intake_done",
            "intake_submitted_at": "fixture",
            "intake_form": {"name": CONTACT},
        }
    )
    with TestClient(bridge_app) as client:

        def post(route):
            response = client.post(BASE + route, json={"market_user_id": UID, "contact_name": CONTACT})
            assert response.status_code == 200, response.text
            return response.json()

        yield post


@pytest.mark.parametrize(
    ("route", "flag"),
    [
        ("wechat/send-connected-welcome", "connected_welcome_sent"),
        ("wechat/send-intake-notice", "intake_form_notice_sent"),
        ("delivery/notify-software", "software_delivery_sent_at"),
        ("demand-form/finalize", "intake_done_notice_sent"),
    ],
)
def test_notice_late_ack(desk, route, flag):
    def outcome():
        result = desk(route)["data"]
        return result["finalize"]["wechat_notice"] if "finalize" in result else result

    first = outcome()
    assert first["delivery_state"] == "queued" and not first["sent"]
    item = claim()
    assert first["send_result"]["id"] == item["id"]
    assert report(item, ok=False)["status"] == "uncertain"
    assert outcome()["delivery_state"] == "unknown"
    assert not pipes.load_pipeline(UID).get(flag)
    assert report(item, ok=True)["status"] == "sent"
    result = outcome()
    assert result["sent"] and not result["send_result"]["readback_verified"]
    assert not result["send_result"]["recipient_confirmed"]
    assert pipes.load_pipeline(UID)[flag]
    outcome()
    assert len(queue._load_active_outbox()) == 1


@pytest.mark.parametrize(
    "fields",
    [
        {"ok": "false"},
        {"ok": True, "clicked": True},
        {"ok": True, "error": "timeout"},
        {"ok": True, "timed_out": True},
    ],
)
def test_ambiguous_ack_never_settles(desk, fields):
    route = "delivery/notify-software"
    desk(route)
    item = claim()
    assert report(item, **fields)["status"] == "uncertain"
    assert desk(route)["delivery_state"] == "unknown"
    assert not pipes.load_pipeline(UID).get("software_delivery_sent_at")
    assert claim() is None


def test_contract_late_ack(desk, monkeypatch):
    registry = Mock()
    repo = registry.contract_expiry_notifications
    repo.was_recently_notified.return_value = False
    monkeypatch.setattr(contract_lifecycle, "get_service_registry", lambda: registry)

    def scan():
        return contract_lifecycle.notify_contract_expiry_items(
            [{"market_user_id": UID, "end_date": "2040-11-02"}], push=True
        )

    assert scan()["pushed"] == 0
    item = claim()
    report(item, ok=False)
    assert scan()["pushed"] == 0
    repo.insert_notification.assert_not_called()
    report(item, ok=True)
    assert scan()["pushed"] == 1 and scan()["pushed"] == 0
    repo.insert_notification.assert_called_once()
    assert repo.insert_notification.call_args.kwargs["push_status"] == "success"
    assert len(queue._load_active_outbox()) == 1


def test_late_change_receipt_marks_ticket_once(desk):
    row = changes.create_change_request(UID, change_type="bug_fix", title="虚构工单")
    route = f"change-requests/{row['id']}/notify-wechat"
    assert not desk(route)["success"]
    item = claim()
    report(item, ok=True)
    assert desk(route)["success"]
    stamp = changes.list_change_requests(UID)[0]["wechat_notified_at"]
    assert stamp and desk(route)["success"]
    assert changes.list_change_requests(UID)[0]["wechat_notified_at"] == stamp
    assert len(queue._load_active_outbox()) == 1


def test_historical_unbound_never_resubmits(desk):
    from app.domain.shared_services.user_cs_demand_form import build_intake_form_url
    from app.domain.shared_services.user_cs_intake_notice import (
        build_intake_form_notice_message,
    )

    text = build_intake_form_notice_message(
        contact_name=CONTACT, form_url=build_intake_form_url(UID, client_name=CONTACT)
    )
    assert not queue.DesktopQueueWeChatSender().send_wechat_message(CONTACT, text)["success"]
    assert queue.enqueue_wechat_active(CONTACT, text, source="host_delivery")["ok"]
    original = claim()
    assert original is None
    for _ in range(2):
        assert desk("wechat/send-intake-notice")["delivery_state"] == "unknown"
    assert len(queue._load_active_outbox()) == 1
    assert not pipes.load_pipeline(UID).get("intake_form_notice_sent")


def test_duplicate_id_rejects_ack_and_blocks_reissue(desk):
    route = "delivery/notify-software"
    desk(route)
    item = claim()
    queue._save_active_outbox([item, dict(item)])
    assert not report(item, ok=True)["ok"]
    assert desk(route)["delivery_state"] == "unknown"
    assert len(queue._load_active_outbox()) == 2
    assert not pipes.load_pipeline(UID).get("software_delivery_sent_at")


def test_ack_route_keeps_desktop_permission_gate(desk, monkeypatch):
    from app.fastapi_routes import desktop_automation
    from fastapi import HTTPException

    desk("delivery/notify-software")
    item = claim()

    def deny(request):
        raise HTTPException(status_code=403)

    monkeypatch.setattr(desktop_automation, "_check_campus_desktop", deny)
    with pytest.raises(HTTPException) as error:
        asyncio.run(desktop_automation.wechat_outbox_ack({"id": item["id"], "ok": True}, None))
    assert error.value.status_code == 403
    assert queue._load_active_outbox()[0]["status"] == "sending"
