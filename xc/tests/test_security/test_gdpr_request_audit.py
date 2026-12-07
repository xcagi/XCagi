"""The request audit and operational logs have different audiences."""

import asyncio
import json
import logging

from starlette.requests import Request

from app.db.models import User
from app.fastapi_routes import gdpr
from tests.fixtures.backend_ci_isolation import isolated_login_host_db as isolated_login_host_db


def test_anonymization_reason_is_retained_only_in_request_audit(tmp_path, monkeypatch, caplog):
    audit_path = tmp_path / "audit.jsonl"
    monkeypatch.setenv("AUDIT_LOG_PATH", str(audit_path))
    monkeypatch.setenv("XCAGI_FEATURE_EXPERIMENTAL_GDPR_API", "1")
    actor = User(id=7001, username="synthetic-audit-owner")
    body = gdpr.GdprEraseRequest(
        reason="Fixture cycle complete",
        confirmation=gdpr.ERASE_CONFIRMATION_PHRASE,
        anonymize_only=True,
    )
    request = Request({"type": "http", "headers": [], "client": ("127.0.0.1", 1)})
    with caplog.at_level(logging.INFO, logger=gdpr.logger.name):
        receipt = asyncio.run(gdpr.gdpr_erase(body, request, actor))

    audit = json.loads(audit_path.read_text(encoding="utf-8"))
    assert audit["action"] == "gdpr.erase.requested"
    assert audit["actor"] == actor.id
    assert str(audit["audit_id"]) == receipt.audit_id
    assert audit["details"]["status"] == receipt.status == "not_accepted"
    assert audit["success"] is False
    assert audit["details"]["reason"] == body.reason
    assert audit["details"]["anonymize_only"] is True
    operational_logs = [r.getMessage() for r in caplog.records if r.name == gdpr.logger.name]
    assert any(
        receipt.audit_id in message and str(actor.id) in message and "anonymize" in message
        for message in operational_logs
    )
    assert all(body.reason not in message for message in operational_logs)


def test_live_session_gets_nonacceptance_receipts_and_no_data_mutation(
    tmp_path, monkeypatch, isolated_login_host_db
):
    import sqlite3
    from contextlib import closing

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.db.session import get_host_db
    from app.infrastructure.session.session_manager import SessionManager
    from app.middleware.error_handler import register_exception_handlers

    with get_host_db() as db:
        actor = User(
            username="test-owner",
            password="unused",
            display_name="Synthetic",
            email="subject@example.test",
        )
        db.add(actor)
        db.flush()
        subject_id = actor.id
        session_id = SessionManager().create_session_with_db(db, subject_id)["session_id"]
        other = User(username="other-subject", password="unused")
        db.add(other)
        db.flush()
        other_session = SessionManager().create_session_with_db(db, other.id)["session_id"]

    audit_path = tmp_path / "subject-audit.jsonl"
    monkeypatch.setenv("AUDIT_LOG_PATH", str(audit_path))
    monkeypatch.setenv("XCAGI_FEATURE_EXPERIMENTAL_GDPR_API", "1")
    app = FastAPI()
    app.include_router(gdpr.router)
    register_exception_handlers(app)
    with TestClient(app, raise_server_exceptions=False) as client:
        erase = {"confirmation": gdpr.ERASE_CONFIRMATION_PHRASE, "reason": "Synthetic request"}
        submissions = [("export", {}), ("erase", erase)]
        for operation, body in submissions:
            assert client.post(f"/api/gdpr/{operation}", json=body).status_code == 401
        assert client.get("/api/gdpr/status/example").status_code == 401
        assert not audit_path.exists()
        client.headers["X-Session-ID"] = session_id
        monkeypatch.setenv("XCAGI_FEATURE_EXPERIMENTAL_GDPR_API", "0")
        disabled = client.post("/api/gdpr/export", json={})
        assert (
            disabled.status_code == 503 and gdpr.ErrorCode.FEATURE_DISABLED.value in disabled.text
        )
        assert not audit_path.exists()
        monkeypatch.setenv("XCAGI_FEATURE_EXPERIMENTAL_GDPR_API", "1")
        issued = []
        for operation, body in submissions:
            response = client.post(f"/api/gdpr/{operation}", json=body)
            assert response.status_code == 503, response.text
            receipt = response.json()
            assert receipt["success"] is False and receipt["status"] == "not_accepted"
            assert receipt["error_code"] == "gdpr_task_executor_unavailable"
            assert "task_id" not in receipt and "download_url" not in receipt
            entry = json.loads(audit_path.read_text(encoding="utf-8").splitlines()[-1])
            assert str(entry["audit_id"]) == receipt["audit_id"]
            assert entry["actor"] == subject_id and entry["action"] == f"gdpr.{operation}.requested"
            assert entry["success"] is False and entry["details"]["status"] == "not_accepted"
            number = receipt["receipt_id"]
            assert number.startswith(f"gdpr-receipt-{receipt['audit_id']}-")
            assert number.rsplit("-", 1)[1] not in audit_path.read_text()
            assert "Synthetic request" not in client.get(f"/api/gdpr/status/{number}").text
            issued.append(number)
        before = audit_path.read_bytes()
        unknown = client.get("/api/gdpr/status/never-issued")
        assert unknown.status_code == 404 and unknown.json()["status"] == "not_found"
        for kind in ("export", "erase"):
            historic = client.get(f"/api/gdpr/status/gdpr-{kind}-a0b1c2d3e4f5")
            assert historic.status_code == 503 and historic.json()["status"] == "unverified"
            assert "progress" not in historic.json() and "download_url" not in historic.json()
        for number in issued:
            read = client.get(f"/api/gdpr/status/{number}")
            assert read.status_code == 200 and read.json()["receipt_id"] == number
            assert read.headers["Cache-Control"] == "private, no-store"
            assert read.json()["status"] == "not_accepted" and read.json()["success"] is False
            assert "details" not in read.json() and "download_url" not in read.json()
            altered = number[:-1] + ("0" if number[-1] != "0" else "1")
            assert client.get(f"/api/gdpr/status/{altered}").status_code == 404
        client.headers["X-Session-ID"] = other_session
        for number in issued:
            other = client.get(f"/api/gdpr/status/{number}")
            assert other.status_code == 404 and other.json() == unknown.json()
        other_read = client.get("/api/gdpr/status/gdpr-erase-a0b1c2d3e4f5")
        assert other_read.status_code == 503 and other_read.json() == historic.json()
        assert audit_path.read_bytes() == before
        client.headers["X-Session-ID"] = session_id
        for damaged in (before + before, before + b"{", None):
            if damaged is None:
                audit_path.rename(tmp_path / "original.jsonl")
            else:
                audit_path.write_bytes(damaged)
            unavailable = client.get(f"/api/gdpr/status/{issued[0]}")
            assert unavailable.status_code == 503
            assert unavailable.json()["status"] == "unverified"
            assert "audit_id" not in unavailable.json() and "receipt_id" not in unavailable.json()

    with closing(sqlite3.connect(isolated_login_host_db.url.database)) as db:
        assert db.execute(
            "SELECT display_name,email FROM users WHERE id=?", (subject_id,)
        ).fetchone() == ("Synthetic", "subject@example.test")
