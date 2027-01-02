"""Public contact privacy-consent contract."""

from __future__ import annotations

import json


def _contact_client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from modstore_server import market_auth_api as ma
    from modstore_server import models
    from modstore_server.api.app_factory import AppConfig, create_app

    db_path = tmp_path / "public_contact.sqlite"
    monkeypatch.setenv("MODSTORE_DB_PATH", str(db_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    models._engine = None
    models._SessionFactory = None
    models.init_db()

    app = create_app(AppConfig(profile="full"))
    return TestClient(app), ma


def _contact_payload(**overrides):
    payload = {
        "name": "张三",
        "email": "lead-privacy@example.com",
        "phone": "13800000000",
        "company": "成都路演客户有限公司",
        "message": "咨询获客工单闭环",
        "source": "offline_event",
        "campaign": "brand_acquisition_2026",
        "medium": "qr",
        "content": "event_offline",
    }
    payload.update(overrides)
    return payload


def test_public_contact_requires_privacy_agreement(tmp_path, monkeypatch):
    client, ma = _contact_client(tmp_path, monkeypatch)
    monkeypatch.setattr(ma, "_notify_cs_intake_webhook", lambda _payload: None)

    res = client.post("/api/public/contact", json=_contact_payload())

    assert res.status_code == 400
    assert "隐私政策" in res.json()["detail"]


def _matching_account():
    from modstore_server.models import User, get_session_factory

    with get_session_factory().begin() as db:
        db.add(
            User(
                username="matching-lead", email=_contact_payload()["email"], password_hash="unused"
            )
        )


def test_public_contact_records_privacy_metadata(tmp_path, monkeypatch):
    from modstore_server.models import LandingContactSubmission, get_session_factory

    client, ma = _contact_client(tmp_path, monkeypatch)
    _matching_account()
    sent_payloads = []
    monkeypatch.setattr(ma, "_notify_cs_intake_webhook", sent_payloads.append)

    res = client.post(
        "/api/public/contact",
        json=_contact_payload(
            privacy_agreed=True,
            privacy_version="2026-06-20",
            privacy_url="/privacy.html",
        ),
    )

    assert res.status_code == 200, res.text
    sf = get_session_factory()
    with sf() as session:
        row = (
            session.query(LandingContactSubmission)
            .filter(LandingContactSubmission.email == "lead-privacy@example.com")
            .order_by(LandingContactSubmission.id.desc())
            .first()
        )
        assert row is not None
        meta = json.loads(row.meta_json)
    assert meta["privacy_agreed"] is True
    assert meta["privacy_version"] == "2026-06-20"
    assert meta["privacy_url"] == "/privacy.html"
    assert meta["privacy_agreed_at"]
    assert meta["campaign"] == "brand_acquisition_2026"
    assert sent_payloads and sent_payloads[0]["market_user_id"] is None
    assert sent_payloads[0]["privacy_agreed"] is True
    assert sent_payloads[0]["privacy_version"] == "2026-06-20"
    assert sent_payloads[0]["privacy_url"] == "/privacy.html"


def test_public_contact_keeps_reviewed_advisor_plan_through_receipt(tmp_path, monkeypatch):
    from modstore_server.models import LandingContactSubmission, get_session_factory

    client, ma = _contact_client(tmp_path, monkeypatch)
    monkeypatch.setattr(ma, "_notify_cs_intake_webhook", lambda _payload: None)
    message = "【修茈科技 · 客户需求问卷】\n" + "流程与验收。" * 2400 + "\n价格边界与试跑演示。"
    data = _contact_payload(source="solutions", message=message, privacy_agreed=True)
    result = client.post("/api/public/contact", json=data)
    assert result.status_code == 200, result.text
    with get_session_factory()() as session:
        assert session.get(LandingContactSubmission, result.json()["id"]).message == message
    assert (
        client.post("/api/public/contact", json={**data, "message": "字" * 32001}).status_code
        == 422
    )


def test_solution_reception_requires_both_scoped_receipts_and_idempotent_original(
    tmp_path, monkeypatch
):
    from uuid import uuid4

    import pytest
    from fastapi import HTTPException

    from modstore_server.models import get_session_factory
    from modstore_server.solution_reception import CUSTOMER, PARTNER, verified_solution_reception

    client, ma = _contact_client(tmp_path, monkeypatch)
    notifications = []
    monkeypatch.setattr(ma, "_notify_cs_intake_webhook", notifications.append)
    monkeypatch.setenv("XCAGI_MARKET_INTERNAL_API_KEY", "isolated-internal-bridge")
    data = _contact_payload(privacy_agreed=True, source="solutions", request_id=str(uuid4()))
    first = client.post("/api/public/contact", json=data)
    assert first.status_code == 200, first.text
    source = first.json()
    assert client.post("/api/public/contact", json=data).json() == source
    assert len(notifications) == 1
    assert (
        client.post("/api/public/contact", json={**data, "message": "不同需求"}).status_code == 409
    )
    uid = source["id"]
    url = f"/api/internal/solution-receptions/{uid}/progress"
    headers = {"X-Internal-Api-Key": "isolated-internal-bridge"}
    actor = "a" * 64

    def submit(**fields):
        return client.post(url, headers=headers, json={"actor": actor, **fields})

    review = {
        "scope": "核对库存",
        "acceptance": "指定十条库存相符",
        "dependencies": "客户提交试点数据",
    }
    assert client.post(url, json={"actor": actor}).status_code == 403
    opened = submit().json()
    assert opened["status"] == "service" and opened["work_order_id"] == source["work_order_id"]
    assert submit(actor="b" * 64).status_code == 409
    assert submit(review=review).status_code == 409
    receipt = {
        "employee_id": CUSTOMER,
        "parent_run_id": "parent-cs",
        "child_run_id": "child-cs",
        "requirements_sha256": opened["requirements_sha256"],
    }
    assert submit(**{**receipt, "requirements_sha256": "c" * 64}).status_code == 409
    assert submit(**receipt).json()["status"] == "awaiting_review"
    assert submit(**receipt).json()["status"] == "awaiting_review"
    with get_session_factory()() as db:
        with pytest.raises(HTTPException):
            verified_solution_reception(db, uid)
    assert submit(review=review).json()["status"] == "partner"
    assert submit(review={**review, "scope": "different"}).status_code == 409
    second = {
        **receipt,
        "employee_id": PARTNER,
        "parent_run_id": "parent-partner",
        "child_run_id": "child-partner",
        "assessment": "已核对指定十条库存的试点范围",
    }
    assessed = submit(**second)
    assert assessed.status_code == 200, assessed.text
    assert assessed.json()["status"] == "assessed"
    with get_session_factory()() as db:
        original = verified_solution_reception(db, uid)
    assert original["customer_service_run_id"] == "child-cs"
    assert original["partner_run_id"] == "child-partner"
    assert original["work_order_id"] == source["work_order_id"]
    assert original["assessment"] == second["assessment"]


def test_solution_replay_is_atomic_and_plain_email_never_binds_customer(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from uuid import uuid4

    from fastapi.dependencies import utils as dependency_utils

    from modstore_server.db.work_orders import WorkOrderEvent
    from modstore_server.models import LandingContactSubmission, get_session_factory

    client, ma = _contact_client(tmp_path, monkeypatch)
    notifications = []
    monkeypatch.setattr(ma, "_notify_cs_intake_webhook", notifications.append)

    _matching_account()

    def forbid_request_model_build(*args, **kwargs):
        raise AssertionError("request model fields must be prepared by create_app")

    monkeypatch.setattr(dependency_utils, "create_model_field", forbid_request_model_build)
    body = _contact_payload(privacy_agreed=True, source="solutions", request_id=str(uuid4()))
    barrier = Barrier(2)

    def submit():
        barrier.wait(timeout=5)
        result = client.post("/api/public/contact", json=body)
        assert result.status_code == 200, result.text
        return result.json()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(submit) for _ in range(2)]
        first, second = (f.result(timeout=10) for f in futures)
    assert first == second
    with get_session_factory()() as db:
        assert db.query(LandingContactSubmission).count() == 1
        assert db.query(WorkOrderEvent).filter_by(event="created").count() == 1
    assert len(notifications) == 1 and notifications[0]["market_user_id"] is None


def test_signed_solution_keeps_source_and_requires_configured_customer_link(tmp_path, monkeypatch):
    import base64
    import hashlib
    import hmac
    import time
    from uuid import uuid4

    from modstore_server import cs_intake_link
    from modstore_server.models import LandingContactSubmission, get_session_factory

    client, ma = _contact_client(tmp_path, monkeypatch)
    monkeypatch.setattr(ma, "_notify_cs_intake_webhook", lambda _payload: None)
    key = "isolated-contact-key"
    monkeypatch.setenv("XCAGI_CS_INTAKE_LINK_SECRET", key)
    monkeypatch.setattr(cs_intake_link, "_LINK_SECRET", key)
    payload = f"11:{int(time.time()) + 300}"
    signature = (
        base64.urlsafe_b64encode(hmac.digest(key.encode(), payload.encode(), hashlib.sha256))
        .decode()
        .rstrip("=")
    )
    token = base64.urlsafe_b64encode(f"{payload}:{signature}".encode()).decode().rstrip("=")
    data = _contact_payload(privacy_agreed=True, source="solutions", cs_uid=11, cs_t=token)
    accepted = client.post("/api/public/contact", json={**data, "request_id": str(uuid4())})
    assert accepted.status_code == 200, accepted.text
    monkeypatch.delenv("XCAGI_CS_INTAKE_LINK_SECRET")
    anonymous = client.post("/api/public/contact", json={**data, "request_id": str(uuid4())})
    assert anonymous.status_code == 200, anonymous.text
    with get_session_factory()() as db:
        bound = db.get(LandingContactSubmission, accepted.json()["id"])
        assert bound.source == "cs_intake"
        meta = json.loads(bound.meta_json)
        assert meta["solution_origin"] is True and meta["market_user_id"] == 11
        plain = db.get(LandingContactSubmission, anonymous.json()["id"])
        assert plain.source == "solutions" and "market_user_id" not in json.loads(plain.meta_json)


def test_reviewed_workflow_is_the_original_work_order_input_and_retains_questionnaire(
    tmp_path, monkeypatch
):
    from uuid import uuid4

    from modstore_server.models import LandingContactSubmission, get_session_factory
    from modstore_server.public_contact_payloads import landing_submission_payload

    client, ma = _contact_client(tmp_path, monkeypatch)
    monkeypatch.setattr(ma, "_notify_cs_intake_webhook", lambda _: None)
    monkeypatch.setattr(ma, "_public_contact_client_key", lambda _: "workflow-questionnaire-source")
    monkeypatch.setenv("XCAGI_MARKET_INTERNAL_API_KEY", "source-receipt-test")
    source = "核对销售订单与回款，有差额通知会计"
    questionnaire = "【修茈科技 · 客户需求问卷】\n岗位角色：财务\n姓名：张三\n■ 补充\n" + source
    data = _contact_payload(
        source="solutions",
        message=source,
        questionnaire=questionnaire,
        privacy_agreed=True,
        request_id=str(uuid4()),
    )
    result = client.post("/api/public/contact", json=data)
    assert result.status_code == 200, result.text
    sid = result.json()["id"]
    assert client.post("/api/public/contact", json=data).json() == result.json()
    assert (
        client.post("/api/public/contact", json={**data, "questionnaire": "更改答案"}).status_code
        == 409
    )
    with get_session_factory()() as db:
        lead = db.get(LandingContactSubmission, sid)
        assert lead.message == source
        assert landing_submission_payload(lead)["questionnaire"] == questionnaire
    opened = client.post(
        f"/api/internal/solution-receptions/{sid}/progress",
        headers={"X-Internal-Api-Key": "source-receipt-test"},
        json={"actor": "c" * 64},
    )
    assert opened.json()["requirements"] == source
