"""Exercise the registered customer notice endpoints against isolated pipeline files."""

from pathlib import Path
from threading import Thread

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.domain.shared_services import user_cs_pipeline as pipelines
from app.infrastructure.mods.mod_manager import import_mod_backend_py

MOD = "xcagi-customer-service-bridge"
PREFIX = f"/api/mod/{MOD}/user-cs/wechat"


@pytest.fixture
def notice_client(tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(pipelines, "_pipeline_roots", lambda: [tmp_path])

    def forbid_external(*args, **kwargs):
        pytest.fail("this isolated test cannot contact a desktop or network service")

    monkeypatch.setattr("socket.socket.connect", forbid_external)
    monkeypatch.setattr("subprocess.Popen", forbid_external)
    app = FastAPI()
    pack = Path(__file__).resolve().parents[2] / "mods" / "bridge" / MOD
    import_mod_backend_py(str(pack), MOD, "blueprints").register_fastapi_routes(app, MOD)
    with TestClient(app) as client:
        yield client


@pytest.mark.parametrize("endpoint", ["send-connected-welcome", "send-intake-notice"])
@pytest.mark.parametrize("contact", ["", "__local_fixture__"], ids=["no-contact", "unavailable"])
def test_unconfirmed_notice_preserves_the_original_customer(
    notice_client, tmp_path, endpoint, contact
):
    uid = 7840
    original = pipelines.save_pipeline(
        {"market_user_id": uid, "stage": "idle", "reconciliation": {"id": "owned-original"}}
    )
    path = tmp_path / f"{uid}.json"
    before = path.read_bytes()
    response = notice_client.post(
        f"{PREFIX}/{endpoint}", json={"market_user_id": uid, "contact_name": contact}
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["success"] is False and payload["data"]["sent"] is False
    after = pipelines.load_pipeline(uid)
    assert after["stage"] == original["stage"], {"stage": after["stage"], "sent": False}
    assert not after.get("connected_welcome_sent") and not after.get("intake_form_notice_sent")
    assert path.read_bytes() == before


@pytest.mark.parametrize("endpoint", ["send-connected-welcome", "send-intake-notice"])
def test_provider_acceptance_without_delivery_evidence_preserves_pipeline(
    notice_client, tmp_path, monkeypatch, endpoint
):
    uid = 7842
    pipelines.save_pipeline({"market_user_id": uid, "stage": "idle", "timeline": []})
    path = tmp_path / f"{uid}.json"
    before = path.read_bytes()

    class AcceptedOnly:
        def send_wechat_message(self, contact, message):
            assert contact == "__local_fixture__" and message
            return {"success": True}

    monkeypatch.setattr(
        "app.domain.shared_services.wechat_delivery.get_wechat_sender", AcceptedOnly
    )
    response = notice_client.post(
        f"{PREFIX}/{endpoint}", json={"market_user_id": uid, "contact_name": "__local_fixture__"}
    )
    assert response.status_code == 200, response.text
    assert response.json()["success"] is False and response.json()["data"]["sent"] is False
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    ("endpoint", "stage", "flag"),
    [
        ("send-connected-welcome", "connected", "connected_welcome_sent"),
        ("send-intake-notice", "intake", "intake_form_notice_sent"),
    ],
)
@pytest.mark.parametrize("advanced", [False, True], ids=["idle", "stage-advanced-during-delivery"])
def test_local_delivery_receipt_updates_only_current_customer_fields(
    notice_client, monkeypatch, tmp_path, endpoint, stage, flag, advanced
):
    uid = 7841
    pipelines.save_pipeline({"market_user_id": uid, "stage": "idle", "timeline": []})
    mailbox = tmp_path / "received.txt"
    worker_errors = []

    def update_during_delivery():
        try:
            current = pipelines.load_pipeline(uid)
            current["reconciliation"] = {"id": "acknowledged-while-provider-was-running"}
            current["timeline"] = [{"event": "reconciled"}]
            if advanced:
                current["stage"] = "quoted"
            pipelines.save_pipeline(current)
        except (OSError, RuntimeError, ValueError) as exc:
            worker_errors.append(exc)

    class LocalMailbox:
        def send_wechat_message(self, contact, message):
            assert contact == "__local_fixture__"
            writer = Thread(target=update_during_delivery)
            writer.start()
            writer.join(5)
            assert not writer.is_alive() and not worker_errors
            with mailbox.open("x", encoding="utf-8") as stream:
                stream.write(message)
            return {"success": True, "status": "sent", "message_sent": mailbox.read_text(encoding="utf-8") == message}

    monkeypatch.setattr(
        "app.domain.shared_services.wechat_delivery.get_wechat_sender", LocalMailbox
    )
    response = notice_client.post(
        f"{PREFIX}/{endpoint}", json={"market_user_id": uid, "contact_name": "__local_fixture__"}
    )
    assert response.status_code == 200, response.text
    assert response.json()["success"] and response.json()["data"]["sent"]
    assert mailbox.read_text(encoding="utf-8") == response.json()["data"]["message"]
    persisted = pipelines.load_pipeline(uid)
    assert persisted[flag] is True
    assert persisted["stage"] == ("quoted" if advanced else stage)
    assert persisted["reconciliation"] == {"id": "acknowledged-while-provider-was-running"}
    assert persisted["timeline"] == [{"event": "reconciled"}]
    if endpoint == "send-intake-notice":
        assert persisted["intake_sent"] is True
    repeated = notice_client.post(
        f"{PREFIX}/{endpoint}", json={"market_user_id": uid, "contact_name": "__local_fixture__"}
    )
    assert repeated.json()["data"] == {"sent": False, "skipped": True, "reason": "already_sent"}
