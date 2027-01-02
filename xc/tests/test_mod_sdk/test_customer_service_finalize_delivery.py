"""Finalize a submitted local form and verify notification replay against physical originals."""

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.domain.shared_services import user_cs_pipeline as pipelines
from app.infrastructure.mods.mod_manager import import_mod_backend_py

MOD = "xcagi-customer-service-bridge"
FINALIZE = f"/api/mod/{MOD}/user-cs/demand-form/finalize"


@pytest.fixture
def submitted(tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(pipelines, "_pipeline_roots", lambda: [tmp_path])

    def block_external(*args, **kwargs):
        pytest.fail("original receipt tests do not contact any external system")

    monkeypatch.setattr("socket.socket.connect", block_external)
    monkeypatch.setattr("subprocess.Popen", block_external)
    app = FastAPI()
    pack = Path(__file__).resolve().parents[2] / "mods" / "bridge" / MOD
    import_mod_backend_py(str(pack), MOD, "blueprints").register_fastapi_routes(app, MOD)
    with TestClient(app) as client:
        yield client


def test_finalize_records_only_one_local_delivery_and_preserves_concurrent_evidence(
    submitted, tmp_path, monkeypatch
):
    uid = 7862
    pipelines.save_pipeline(
        {
            "market_user_id": uid,
            "stage": "intake_done",
            "intake_submitted_at": "2026-01-10T08:00:00+00:00",
            "intake_form": {"name": "__local_fixture__", "company": "local-company"},
        }
    )
    mailbox = tmp_path / "local-receipts.txt"

    class LocalMailbox:
        def send_wechat_message(self, contact, message):
            assert contact == "__local_fixture__" and message
            doc = pipelines.load_pipeline(uid)
            doc["reconciliation"] = {"id": "original-while-delivering"}
            doc["stage"] = "quoted"
            pipelines.save_pipeline(doc)
            with mailbox.open("a", encoding="utf-8") as stream:
                stream.write("delivered\n")
            return {"success": True, "status": "sent", "message_sent": True}

    monkeypatch.setattr(
        "app.domain.shared_services.wechat_delivery.get_wechat_sender", LocalMailbox
    )
    results = []
    for _ in range(2):
        response = submitted.post(FINALIZE, json={"market_user_id": uid})
        assert response.status_code == 200 and response.json()["success"], response.text
        results.append(response.json()["data"])
    rows = mailbox.read_text(encoding="utf-8").splitlines()
    source = pipelines.load_pipeline(uid)
    evidence = {
        "deliveries": len(rows),
        "retained_reconciliation": source.get("reconciliation")
        == {"id": "original-while-delivering"},
        "retained_stage": source["stage"],
        "delivery_flag": source.get("intake_form_notice_sent"),
        "completion_flag": source.get("intake_done_notice_sent"),
    }
    assert rows == ["delivered"], evidence
    assert evidence["retained_reconciliation"] and evidence["retained_stage"] == "quoted"
    assert evidence["delivery_flag"] and evidence["completion_flag"]
    assert results[0]["finalize"]["wechat_notice"]["sent"] is True
    assert results[1]["finalize"]["wechat_notice"]["sent"] is False
    assert results[1]["finalize"]["wechat_notice"]["reason"] == "already_sent"
    assert results[1]["pipeline"] == source


def test_finalize_without_a_recipient_preserves_failure_and_archives_locally(submitted, tmp_path):
    uid = 7863
    pipelines.save_pipeline(
        {
            "market_user_id": uid,
            "stage": "intake_done",
            "intake_submitted_at": "original-date",
            "intake_form": {},
            "reconciliation": {"id": "existing-receipt"},
        }
    )
    response = submitted.post(FINALIZE, json={"market_user_id": uid})
    assert response.status_code == 200 and response.json()["success"], response.text
    data = response.json()["data"]
    assert data["finalize"]["wechat_notice"]["sent"] is False
    assert "未找到" in data["finalize"]["wechat_notice"]["error"]
    actual = pipelines.load_pipeline(uid)
    assert actual["crm_funnel_synced_at"] and actual["crm_opportunity_id"] == uid
    assert actual["stage"] == "intake_done" and actual["reconciliation"] == {
        "id": "existing-receipt"
    }
    assert not actual.get("intake_done_notice_sent") and not actual.get("intake_form_notice_sent")


def test_finalize_from_older_submitted_snapshot_merges_only_archival_fields(submitted):
    from app.domain.shared_services.user_cs_intake_finalize import finalize_intake_submission

    uid = 7864
    old = pipelines.save_pipeline(
        {
            "market_user_id": uid,
            "stage": "intake_done",
            "intake_submitted_at": "initial",
            "intake_form": {"company": "owned-business"},
        }
    )
    latest = pipelines.save_pipeline(
        {
            **old,
            "stage": "quoted",
            "reconciliation": {"id": "subsequent-commit"},
            "timeline": [{"event": "acknowledged"}],
        }
    )
    result, _ = finalize_intake_submission(uid, old)
    reopened = pipelines.load_pipeline(uid)
    assert result == reopened
    assert reopened["erp_customer_name"] == "owned-business" and reopened["crm_funnel_synced_at"]
    for key in ("stage", "timeline", "reconciliation"):
        assert reopened[key] == latest[key]


def test_confirmed_external_effect_with_failed_local_settlement_is_not_replayed(
    submitted, tmp_path, monkeypatch
):
    import json
    import os

    uid = 7865
    pipelines.save_pipeline(
        {
            "market_user_id": uid,
            "stage": "intake_done",
            "intake_submitted_at": "original-form",
            "intake_form": {"name": "__local_fixture__"},
        }
    )
    mailbox = tmp_path / "delivered.txt"

    class LocalMailbox:
        def send_wechat_message(self, contact, message):
            assert contact == "__local_fixture__" and message
            with mailbox.open("a", encoding="utf-8") as stream:
                stream.write("confirmed\n")
            return {"success": True, "status": "sent", "message_sent": True}

    monkeypatch.setattr(
        "app.domain.shared_services.wechat_delivery.get_wechat_sender", LocalMailbox
    )
    replace = os.replace
    original = tmp_path / f"{uid}.json"

    def fail_only_confirmed_settlement(source, target):
        if Path(target) == original and json.loads(Path(source).read_text()).get(
            "intake_done_notice_sent"
        ):
            raise OSError("isolated customer document unavailable during settlement")
        return replace(source, target)

    with monkeypatch.context() as fault:
        fault.setattr(os, "replace", fail_only_confirmed_settlement)
        first = submitted.post(FINALIZE, json={"market_user_id": uid})
    assert first.status_code == 200, first.text
    notice = first.json()["data"]["finalize"]["wechat_notice"]
    assert notice["sent"] is True and notice["reconciliation_required"] is True
    pending = pipelines.load_pipeline(uid)["intake_done_notice_pending"]
    assert pending["submitted_at"] == "original-form" and len(pending["request_sha256"]) == 64
    repeated = submitted.post(FINALIZE, json={"market_user_id": uid})
    assert repeated.status_code == 200, repeated.text
    withheld = repeated.json()["data"]["finalize"]["wechat_notice"]
    assert withheld["sent"] is False and withheld["reconciliation_required"] is True
    assert withheld["reason"] == "delivery_reconciliation_required"
    assert mailbox.read_text().splitlines() == ["confirmed"]
    assert pipelines.load_pipeline(uid)["intake_done_notice_pending"] == pending


def test_known_non_delivery_releases_the_original_finalization_attempt(submitted):
    uid = 7866
    pipelines.save_pipeline(
        {
            "market_user_id": uid,
            "stage": "intake_done",
            "intake_submitted_at": "original-form",
            "intake_form": {"name": "__local_fixture__"},
        }
    )
    for _ in range(2):
        response = submitted.post(FINALIZE, json={"market_user_id": uid})
        assert response.status_code == 200, response.text
        notice = response.json()["data"]["finalize"]["wechat_notice"]
        assert notice["sent"] is False and notice["send_result"]["message_sent"] is False
        state = pipelines.load_pipeline(uid)
        assert "intake_done_notice_pending" not in state and not state.get(
            "intake_done_notice_sent"
        )


def test_parallel_finalizers_send_once_and_never_hold_customer_lock_during_delivery(
    submitted, tmp_path, monkeypatch
):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    uid = 7867
    pipelines.save_pipeline(
        {
            "market_user_id": uid,
            "stage": "intake_done",
            "intake_submitted_at": "original-form",
            "intake_form": {"name": "__local_fixture__"},
        }
    )
    entered, release = Event(), Event()
    mailbox = tmp_path / "one-receipt.txt"

    class PausedMailbox:
        def send_wechat_message(self, contact, message):
            assert contact == "__local_fixture__" and message
            entered.set()
            assert release.wait(10)
            with mailbox.open("a", encoding="utf-8") as stream:
                stream.write("received\n")
            return {"success": True, "status": "sent", "message_sent": True}

    monkeypatch.setattr(
        "app.domain.shared_services.wechat_delivery.get_wechat_sender", PausedMailbox
    )
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(submitted.post, FINALIZE, json={"market_user_id": uid})
        try:
            assert entered.wait(5)
            other = executor.submit(submitted.post, FINALIZE, json={"market_user_id": uid})
            pending = other.result(timeout=5)
            assert pending.json()["data"]["finalize"]["wechat_notice"]["reconciliation_required"]
        finally:
            release.set()
        sent = first.result(timeout=5)
        assert sent.json()["data"]["finalize"]["wechat_notice"]["sent"] is True
    assert mailbox.read_text().splitlines() == ["received"]
    assert "intake_done_notice_pending" not in pipelines.load_pipeline(uid)
