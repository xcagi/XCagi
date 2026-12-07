"""Public contact privacy-consent contract."""

from __future__ import annotations

import json


def _contact_client(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from modstore_server import market_auth_api as ma
    from modstore_server import models

    db_path = tmp_path / "public_contact.sqlite"
    monkeypatch.setenv("MODSTORE_DB_PATH", str(db_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    models._engine = None
    models._SessionFactory = None
    models.init_db()

    app = FastAPI()
    app.include_router(ma.router, prefix="/api")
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


def test_public_contact_records_privacy_metadata(tmp_path, monkeypatch):
    from modstore_server.models import LandingContactSubmission, get_session_factory

    client, ma = _contact_client(tmp_path, monkeypatch)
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
    assert sent_payloads
    assert sent_payloads[0]["privacy_agreed"] is True
    assert sent_payloads[0]["privacy_version"] == "2026-06-20"
    assert sent_payloads[0]["privacy_url"] == "/privacy.html"


def test_solution_reception_requires_both_scoped_receipts_and_idempotent_original(tmp_path, monkeypatch):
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
    assert client.post("/api/public/contact", json={**data, "message": "不同需求"}).status_code == 409
    uid = source["id"]
    url = f"/api/internal/solution-receptions/{uid}/progress"
    headers = {"X-Internal-Api-Key": "isolated-internal-bridge"}
    actor = "a" * 64

    def submit(**fields):
        return client.post(url, headers=headers, json={"actor": actor, **fields})

    review = {"scope": "核对库存", "acceptance": "指定十条库存相符", "dependencies": "客户提交试点数据"}
    assert client.post(url, json={"actor": actor}).status_code == 403
    opened = submit().json()
    assert opened["status"] == "service" and opened["work_order_id"] == source["work_order_id"]
    assert submit(actor="b" * 64).status_code == 409
    assert submit(review=review).status_code == 409
    receipt = {"employee_id": CUSTOMER, "parent_run_id": "parent-cs", "child_run_id": "child-cs",
               "requirements_sha256": opened["requirements_sha256"]}
    assert submit(**{**receipt, "requirements_sha256": "c" * 64}).status_code == 409
    assert submit(**receipt).json()["status"] == "awaiting_review"
    assert submit(**receipt).json()["status"] == "awaiting_review"
    with get_session_factory()() as db:
        with pytest.raises(HTTPException):
            verified_solution_reception(db, uid)
    assert submit(review=review).json()["status"] == "partner"
    assert submit(review={**review, "scope": "different"}).status_code == 409
    second = {**receipt, "employee_id": PARTNER, "parent_run_id": "parent-partner",
              "child_run_id": "child-partner", "assessment": "已核对指定十条库存的试点范围"}
    assessed = submit(**second)
    assert assessed.status_code == 200, assessed.text
    assert assessed.json()["status"] == "assessed"
    with get_session_factory()() as db:
        original = verified_solution_reception(db, uid)
    assert original["customer_service_run_id"] == "child-cs"
    assert original["partner_run_id"] == "child-partner"
    assert original["work_order_id"] == source["work_order_id"]
    assert original["assessment"] == second["assessment"]
