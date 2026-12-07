"""Tests for app.fastapi_routes.gdpr — coverage ramp."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.exceptions import (
    AuthenticationError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from app.fastapi_routes.gdpr import (
    ALLOWED_RECTIFY_FIELDS,
    ERASE_CONFIRMATION_PHRASE,
    GdprEraseRequest,
    GdprExportRequest,
    GdprRectifyRequest,
    _client_ip,
    _require_gdpr_enabled,
    _require_self_or_admin,
    get_current_user,
    router,
)
from app.infrastructure.auth.dependencies import get_logged_in_user
from tests.fixtures.backend_ci_isolation import isolated_login_host_db as isolated_login_host_db


# ---------------------------------------------------------------------------
# _require_gdpr_enabled
# ---------------------------------------------------------------------------
class TestRequireGdprEnabled:
    @patch("app.fastapi_routes.gdpr.is_enabled", return_value=True)
    def test_enabled_passes(self, mock_enabled):
        _require_gdpr_enabled()  # Should not raise

    @patch("app.fastapi_routes.gdpr.is_enabled", return_value=False)
    def test_disabled_raises_503(self, mock_enabled):
        with pytest.raises(HTTPException) as exc_info:
            _require_gdpr_enabled()
        assert exc_info.value.status_code == 503
        assert "/login/legal/privacy-policy" in exc_info.value.detail["message"]


# ---------------------------------------------------------------------------
# _require_self_or_admin
# ---------------------------------------------------------------------------
class TestRequireSelfOrAdmin:
    def test_self_access_allowed(self):
        user = MagicMock()
        user.id = 42
        user.role = "user"
        _require_self_or_admin(42, user)  # Should not raise

    def test_admin_access_allowed(self):
        user = MagicMock()
        user.id = 1
        user.role = "admin"
        _require_self_or_admin(42, user)  # Should not raise

    def test_super_admin_access_allowed(self):
        user = MagicMock()
        user.id = 1
        user.role = "super_admin"
        _require_self_or_admin(42, user)  # Should not raise

    def test_other_user_forbidden(self):
        user = MagicMock()
        user.id = 1
        user.role = "user"
        with pytest.raises(PermissionDeniedError):
            _require_self_or_admin(42, user)


# ---------------------------------------------------------------------------
# _client_ip
# ---------------------------------------------------------------------------
class TestClientIp:
    def test_x_forwarded_for(self):
        request = MagicMock()
        request.headers.get.return_value = "1.2.3.4, 5.6.7.8"
        request.client = MagicMock()
        request.client.host = "9.10.11.12"
        result = _client_ip(request)
        assert result == "1.2.3.4"

    def test_no_forwarded_for(self):
        request = MagicMock()
        request.headers.get.return_value = ""
        request.client = MagicMock()
        request.client.host = "9.10.11.12"
        result = _client_ip(request)
        assert result == "9.10.11.12"

    def test_no_client(self):
        request = MagicMock()
        request.headers.get.return_value = ""
        request.client = None
        result = _client_ip(request)
        assert result == ""


# ---------------------------------------------------------------------------
# GdprExportRequest
# ---------------------------------------------------------------------------
class TestGdprExportRequest:
    def test_defaults(self):
        req = GdprExportRequest()
        assert req.include_audit is True
        assert req.include_sessions is True
        assert req.format == "json"

    def test_csv_format(self):
        req = GdprExportRequest(format="csv")
        assert req.format == "csv"

    def test_invalid_format(self):
        with pytest.raises(ValueError):
            GdprExportRequest(format="xml")


# ---------------------------------------------------------------------------
# GdprEraseRequest
# ---------------------------------------------------------------------------
class TestGdprEraseRequest:
    def test_valid_confirmation(self):
        req = GdprEraseRequest(reason="test", confirmation=ERASE_CONFIRMATION_PHRASE)
        assert req.confirmation == ERASE_CONFIRMATION_PHRASE

    def test_invalid_confirmation(self):
        with pytest.raises(ValueError):
            GdprEraseRequest(reason="test", confirmation="WRONG")

    def test_anonymize_only_default(self):
        req = GdprEraseRequest(reason="test", confirmation=ERASE_CONFIRMATION_PHRASE)
        assert req.anonymize_only is False


# ---------------------------------------------------------------------------
# GdprRectifyRequest
# ---------------------------------------------------------------------------
class TestGdprRectifyRequest:
    def test_valid_fields(self):
        req = GdprRectifyRequest(fields={"email": "new@test.com"}, reason="typo")
        assert "email" in req.fields

    def test_empty_fields_rejected(self):
        with pytest.raises(ValueError):
            GdprRectifyRequest(fields={}, reason="typo")

    def test_empty_reason_rejected(self):
        with pytest.raises(ValueError):
            GdprRectifyRequest(fields={"email": "a@b.com"}, reason="")


# ---------------------------------------------------------------------------
# Route integration tests (using dependency_overrides)
# ---------------------------------------------------------------------------


def _make_app() -> TestClient:
    from fastapi.responses import JSONResponse

    app = FastAPI()
    # Register exception handlers so custom exceptions are converted to HTTP responses
    app.add_exception_handler(
        ValidationError,
        lambda req, exc: JSONResponse(status_code=400, content={"detail": str(exc)}),
    )
    app.add_exception_handler(
        PermissionDeniedError,
        lambda req, exc: JSONResponse(status_code=403, content={"detail": str(exc)}),
    )
    app.add_exception_handler(
        AuthenticationError,
        lambda req, exc: JSONResponse(status_code=401, content={"detail": str(exc)}),
    )
    app.add_exception_handler(
        NotFoundError,
        lambda req, exc: JSONResponse(status_code=404, content={"detail": str(exc)}),
    )
    app.include_router(router)
    # Override get_current_user dependency
    mock_user = MagicMock()
    mock_user.id = 42
    mock_user.role = "user"
    app.dependency_overrides[get_current_user] = lambda: mock_user
    app.dependency_overrides[get_logged_in_user] = lambda: mock_user
    return TestClient(app)


class TestGdprExportEndpoint:
    @patch("app.fastapi_routes.gdpr.is_enabled", return_value=True)
    def test_export_returns_unaccepted_audit_receipt(self, mock_enabled, tmp_path, monkeypatch):
        audit_path = tmp_path / "audit.jsonl"
        monkeypatch.setenv("AUDIT_LOG_PATH", str(audit_path))
        client = _make_app()
        resp = client.post("/api/gdpr/export", json={"format": "json"})
        assert resp.status_code == 503
        data = resp.json()
        assert data["success"] is False
        assert data["status"] == "not_accepted"
        assert data["audit_persisted"] is True
        assert data["error_code"] == "gdpr_task_executor_unavailable"
        assert "/login/legal/privacy-policy" in data["message"]
        assert "task_id" not in data and "download_url" not in data
        audit = json.loads(audit_path.read_text(encoding="utf-8"))
        assert str(audit["audit_id"]) == data["audit_id"]
        assert audit["actor"] == 42 and audit["success"] is False
        assert audit["details"]["format"] == "json"

    @patch("app.fastapi_routes.gdpr.is_enabled", return_value=True)
    def test_export_does_not_claim_unwritten_audit(self, mock_enabled, tmp_path, monkeypatch):
        monkeypatch.setenv("AUDIT_LOG_PATH", str(tmp_path))
        response = _make_app().post("/api/gdpr/export", json={"format": "json"})
        assert response.status_code == 503
        receipt = response.json()
        assert receipt["status"] == "not_accepted"
        assert receipt["audit_persisted"] is False
        assert "audit_id" not in receipt and "receipt_id" not in receipt

    @patch("app.fastapi_routes.gdpr.is_enabled", return_value=False)
    def test_export_disabled(self, mock_enabled):
        client = _make_app()
        resp = client.post("/api/gdpr/export", json={"format": "json"})
        assert resp.status_code == 503


class TestGdprEraseEndpoint:
    @patch("app.fastapi_routes.gdpr.is_enabled", return_value=True)
    def test_erase_returns_unaccepted_audit_receipt(self, mock_enabled, tmp_path, monkeypatch):
        audit_path = tmp_path / "audit.jsonl"
        monkeypatch.setenv("AUDIT_LOG_PATH", str(audit_path))
        client = _make_app()
        resp = client.post(
            "/api/gdpr/erase",
            json={
                "reason": "test erase",
                "confirmation": ERASE_CONFIRMATION_PHRASE,
            },
        )
        assert resp.status_code == 503
        data = resp.json()
        assert data["success"] is False and data["status"] == "not_accepted"
        assert "confirmation_token" not in data and "task_id" not in data
        assert "/login/legal/privacy-policy" in data["message"]
        audit = json.loads(audit_path.read_text(encoding="utf-8"))
        assert str(audit["audit_id"]) == data["audit_id"]
        assert audit["actor"] == 42 and audit["success"] is False
        assert audit["details"]["irreversible"] is True
        assert audit["details"]["reason"] == "test erase"

    @patch("app.fastapi_routes.gdpr.is_enabled", return_value=True)
    def test_erase_wrong_confirmation(self, mock_enabled):
        client = _make_app()
        resp = client.post(
            "/api/gdpr/erase",
            json={"reason": "test", "confirmation": "WRONG"},
        )
        assert resp.status_code == 422  # Pydantic validation error


class TestGdprRectifyEndpoint:
    def test_rectify_commits_only_supported_fields(
        self, tmp_path, monkeypatch, isolated_login_host_db
    ):
        from app.db.models import User
        from app.db.session import get_host_db
        from app.infrastructure.session.session_manager import SessionManager
        from app.middleware.error_handler import register_exception_handlers

        with get_host_db() as db:
            subject = User(
                username="rectify-test",
                password="unused",
                display_name="before",
                email="old@example.test",
                mp_phone="linked-number",
                wx_avatar_url="linked-avatar",
            )
            db.add(subject)
            db.flush()
            subject_id = subject.id
            session_id = SessionManager().create_session_with_db(db, subject_id)["session_id"]

        def read_profile():
            with closing(sqlite3.connect(isolated_login_host_db.url.database)) as conn:
                return conn.execute(
                    "SELECT display_name, email, mp_phone, wx_avatar_url FROM users WHERE id = ?",
                    (subject_id,),
                ).fetchone()

        audit = tmp_path / "audit.jsonl"
        monkeypatch.setenv("AUDIT_LOG_PATH", str(audit))
        monkeypatch.setenv("XCAGI_FEATURE_EXPERIMENTAL_GDPR_API", "1")
        app = FastAPI()
        app.include_router(router)
        register_exception_handlers(app)
        path = "/api/gdpr/rectify"
        values = {"display_name": "updated", "email": "new@example.test"}
        with TestClient(app, raise_server_exceptions=False) as client:
            body = {"fields": values, "reason": "synthetic correction"}
            assert client.post(path, json=body).status_code == 401
            client.headers["X-Session-ID"] = session_id
            response = client.post(path, json=body)
            assert response.status_code == 200
            receipt = response.json()
            assert receipt["user_id"] == subject_id
            assert receipt["fields"] == sorted(values)
            assert read_profile() == (
                "updated",
                "new@example.test",
                "linked-number",
                "linked-avatar",
            )
            saved_audit = audit.read_bytes()
            entry = json.loads(saved_audit)
            assert entry["action"] == "gdpr.rectify.applied"
            assert entry["audit_id"] == receipt["audit_id"]
            assert entry["actor"] == subject_id
            assert entry["success"] is True
            assert entry["details"]["fields"] == sorted(values)

            for unsupported in ("address", "avatar_url", "bio", "phone"):
                for fields in (
                    {unsupported: "unused"},
                    {"display_name": "partial", unsupported: "unused"},
                ):
                    rejected = client.post(path, json={"fields": fields, "reason": "synthetic"})
                    assert rejected.status_code == 422, rejected.text
                    assert read_profile() == (
                        "updated",
                        "new@example.test",
                        "linked-number",
                        "linked-avatar",
                    )
                    assert audit.read_bytes() == saved_audit

            monkeypatch.setenv("AUDIT_LOG_PATH", str(tmp_path))
            result = client.post(
                path, json={"fields": {"display_name": "final"}, "reason": "synthetic"}
            )
            assert result.status_code == 200
            assert result.json()["audit_persisted"] is False
            assert result.json()["audit_id"] is None
            assert read_profile()[0] == "final"
            assert audit.read_bytes() == saved_audit

    @patch("app.fastapi_routes.gdpr.is_enabled", return_value=True)
    def test_rectify_invalid_field(self, mock_enabled):
        client = _make_app()
        resp = client.post(
            "/api/gdpr/rectify",
            json={"fields": {"password": "hacked"}, "reason": "attack"},
        )
        # ValidationError is caught by our exception handler → 400
        assert resp.status_code == 400


class TestGdprStatusEndpoint:
    @patch("app.fastapi_routes.gdpr.is_enabled", return_value=True)
    def test_status_rejects_never_issued_id(self, mock_enabled):
        client = _make_app()
        resp = client.get("/api/gdpr/status/test-task-id")
        assert resp.status_code == 404
        data = resp.json()
        assert data["status"] == "not_found" and data["success"] is False
        assert "progress" not in data

    @pytest.mark.parametrize("operation", ["export", "erase"])
    def test_historical_shaped_ids_have_unverified_status(self, operation, monkeypatch):
        monkeypatch.setenv("XCAGI_FEATURE_EXPERIMENTAL_GDPR_API", "1")
        resp = _make_app().get(f"/api/gdpr/status/gdpr-{operation}-a0b1c2d3e4f5")
        assert resp.status_code == 503
        assert resp.json()["status"] == "unverified"
        assert resp.json()["error_code"] == "gdpr_task_status_unavailable"
        assert "/login/legal/privacy-policy" in resp.json()["message"]
        assert "download_url" not in resp.json()


def test_gdpr_routes_match_published_openapi():
    live = _make_app().app.openapi()
    contract_path = Path(__file__).resolve().parents[2] / "assets/contracts/openapi.json"
    published = json.loads(contract_path.read_text(encoding="utf-8"))
    for path, operations in live["paths"].items():
        assert published["paths"][path] == operations, path
    assert published["components"]["schemas"]["GdprTaskReceipt"] == (
        live["components"]["schemas"]["GdprTaskReceipt"]
    )


class TestAllowedRectifyFields:
    def test_expected_fields_present(self):
        assert {"email", "display_name"} == ALLOWED_RECTIFY_FIELDS

    def test_sensitive_fields_absent(self):
        assert "password" not in ALLOWED_RECTIFY_FIELDS
        assert "role" not in ALLOWED_RECTIFY_FIELDS
