"""管理员审计日志 API。"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.infrastructure.auth.dependencies import get_logged_in_user
from tests.fixtures.backend_ci_isolation import isolated_login_host_db as isolated_login_host_db


@pytest.fixture(autouse=True)
def _disable_lan_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LAN_GUARD_ENABLED", "0")
    from app.security.lan_config import reset_lan_config_cache
    from app.security.lan_settings_store import LanSettingsOverride

    monkeypatch.setattr(
        "app.security.lan_settings_store.load_overrides",
        lambda: LanSettingsOverride(enabled=False),
    )
    reset_lan_config_cache()


def test_admin_audit_logs_requires_auth(client: TestClient) -> None:
    resp = client.get("/api/admin/audit-logs")
    assert resp.status_code == 401


def test_admin_audit_logs_csv_export(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log_file = tmp_path / "audit.jsonl"
    log_file.write_text(
        json.dumps({"action": "auth_login", "success": True, "user_id": "u1"}) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("AUDIT_LOG_PATH", str(log_file))

    def _fake_admin(_request=None):
        return SimpleNamespace(id=1, username="admin", role="admin", tier="admin", tenant_id=None)

    client.app.dependency_overrides[get_logged_in_user] = _fake_admin
    try:
        resp = client.get("/api/admin/audit-logs?format=csv&limit=10")
        assert resp.status_code == 200, resp.text
        assert "text/csv" in resp.headers.get("content-type", "")
        assert "auth_login" in resp.text
    finally:
        client.app.dependency_overrides.pop(get_logged_in_user, None)


def test_admin_csv_escapes_headers_and_text_without_changing_receipt(tmp_path, monkeypatch):
    from fastapi import FastAPI

    from app.fastapi_routes.domains.admin_audit.admin_audit_routes import router

    path = tmp_path / "audit.jsonl"
    record = {
        "audit_id": 31,
        "=label": "+first",
        "'=label": "literal",
        "actor": "  @operator",
        "amount": -17,
        "action": "normal, text",
        "note": "-label",
    }
    original = (json.dumps(record) + "\n").encode()
    path.write_bytes(original)
    monkeypatch.setenv("AUDIT_LOG_PATH", str(path))
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_logged_in_user] = lambda: SimpleNamespace(
        role="admin", tier="admin", tenant_id=None
    )
    with TestClient(app) as client:
        response = client.get("/api/admin/audit-logs?format=csv")
        assert response.status_code == 200
        assert list(csv.DictReader(io.StringIO(response.text))) == [{
            "audit_id": "31",
            "''=label": "'+first",
            "'=label": "literal",
            "actor": "'  @operator",
            "amount": "-17",
            "action": "normal, text",
            "note": "'-label",
        }]
        receipt = client.get("/api/admin/audit-logs/31")
        assert receipt.status_code == 200
        assert receipt.json()["data"] == record
    assert path.read_bytes() == original


def test_admin_audit_logs_returns_items(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log_file = tmp_path / "audit.jsonl"
    log_file.write_text(
        json.dumps({"action": "auth_login", "success": True}) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("AUDIT_LOG_PATH", str(log_file))

    def _fake_admin(_request=None):
        return SimpleNamespace(id=1, username="admin", role="admin", tier="admin", tenant_id=None)

    client.app.dependency_overrides[get_logged_in_user] = _fake_admin
    try:
        resp = client.get("/api/admin/audit-logs?limit=10")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body.get("success") is True
        assert body["data"]["total"] >= 1
    finally:
        client.app.dependency_overrides.pop(get_logged_in_user, None)



def test_audit_source_reports_corrupt_or_unavailable(tmp_path, monkeypatch):
    from app.domain.app_pure.audit_log_reader import (
        AuditSourceUnavailable,
        export_audit_log_csv,
        list_audit_log_entries,
    )

    monkeypatch.setenv("AUDIT_LOG_PATH", str(tmp_path))
    assert list_audit_log_entries()["source_status"] == "unavailable"
    path = tmp_path / "audit.jsonl"
    monkeypatch.setenv("AUDIT_LOG_PATH", str(path))
    assert list_audit_log_entries()["source_status"] == "not_found"
    path.write_text('{"action":"valid"}\n{broken', encoding="utf-8")
    data = list_audit_log_entries()
    assert data["source_status"] == "partial" and data["total"] == 1
    with pytest.raises(AuditSourceUnavailable):
        export_audit_log_csv()


def test_audit_readback_refuses_whitespace_only_partial_tail(tmp_path, monkeypatch):
    from app.domain.app_pure.audit_log_reader import (
        AuditSourceUnavailable,
        export_audit_log_csv,
        list_audit_log_entries,
        read_audit_receipt,
    )

    path = tmp_path / "audit.jsonl"
    monkeypatch.setenv("AUDIT_LOG_PATH", str(path))
    path.write_bytes(b'{"audit_id":17}\r\n \t\r\n')
    assert read_audit_receipt(17) == {"audit_id": 17}
    with path.open("ab") as stream:
        stream.write(b" \t")
    data = list_audit_log_entries()
    assert data["items"] == [{"audit_id": 17}]
    assert data["source_status"] == "partial"
    with pytest.raises(AuditSourceUnavailable, match="partial"):
        read_audit_receipt(17)
    with pytest.raises(AuditSourceUnavailable, match="partial"):
        export_audit_log_csv()


def test_admin_audit_csv_honors_export_and_list_limits(tmp_path, monkeypatch):
    from fastapi import FastAPI

    from app.fastapi_routes.domains.admin_audit.admin_audit_routes import router

    path = tmp_path / "audit.jsonl"
    path.write_text("".join(json.dumps({"audit_id": i}) + "\n" for i in range(501)))
    monkeypatch.setenv("AUDIT_LOG_PATH", str(path))
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_logged_in_user] = lambda: SimpleNamespace(
        role="admin", tier="admin", tenant_id=None
    )
    with TestClient(app) as client:
        endpoint = "/api/admin/audit-logs"
        for query, count in [
            ("format=csv&limit=500", 500),
            ("format=csv", 500),
            ("format=csv&limit=1", 1),
        ]:
            response = client.get(endpoint + "?" + query)
            assert response.status_code == 200
            rows = list(csv.DictReader(io.StringIO(response.text)))
            assert len(rows) == count
            assert rows[0]["audit_id"] == "500"
        assert client.get(endpoint + "?limit=201").status_code == 422
        assert client.get(endpoint + "?format=csv&limit=2001").status_code == 422


def test_admin_audit_routes_match_published_openapi():
    from fastapi import FastAPI

    from app.fastapi_routes.domains.admin_audit.admin_audit_routes import router

    app = FastAPI()
    app.include_router(router)
    spec = Path(__file__).resolve().parents[2] / "assets/contracts/openapi.json"
    published = json.loads(spec.read_text(encoding="utf-8"))
    for path, operations in app.openapi()["paths"].items():
        assert published["paths"][path] == operations



def test_admin_audit_csv_refuses_incomplete_source(client, tmp_path, monkeypatch):
    path = tmp_path / "audit.jsonl"
    path.write_text('{"action":"valid"}\n{broken', encoding="utf-8")
    monkeypatch.setenv("AUDIT_LOG_PATH", str(path))
    client.app.dependency_overrides[get_logged_in_user] = lambda: SimpleNamespace(
        id=1, username="admin", role="admin", tier="admin", tenant_id=None
    )
    try:
        listed = client.get("/api/admin/audit-logs")
        assert listed.json()["data"]["source_status"] == "partial"
        exported = client.get("/api/admin/audit-logs?format=csv")
        assert exported.status_code == 503
    finally:
        client.app.dependency_overrides.pop(get_logged_in_user, None)


def test_read_persisted_receipt_by_id(tmp_path, monkeypatch, isolated_login_host_db):
    from fastapi import FastAPI

    from app.db.models.user import User
    from app.db.session import get_host_db
    from app.fastapi_routes.domains.admin_audit.admin_audit_routes import router
    from app.infrastructure.session.session_manager import SessionManager
    from app.utils.logging.audit_logger import audit_log

    path = tmp_path / "audit.jsonl"
    monkeypatch.setenv("AUDIT_LOG_PATH", str(path))
    receipt = audit_log("tool.revoked", actor_id="operator", details={"password": "test-only"})
    assert isinstance(receipt, int)
    app = FastAPI()
    app.include_router(router)
    manager = SessionManager()
    monkeypatch.setattr("app.application.facades.session_facade.get_session_service", lambda: manager)
    with get_host_db() as db:
        account = User(username="audit-admin", password="unused", role="admin", tier="admin")
        db.add(account)
        db.flush()
        user_id = account.id
        session_id = manager.create_session_with_db(db, user_id)["session_id"]
    with TestClient(app, headers={"X-Session-ID": session_id}) as client:
        url = f"/api/admin/audit-logs/{receipt}"
        response = client.get(url)
        assert response.status_code == 200
        assert response.json()["audit_id"] == str(receipt)
        assert response.json()["data"] == json.loads(path.read_bytes())
        listed = client.get("/api/admin/audit-logs").json()["data"]["items"]
        assert listed == [response.json()["data"]]
        assert listed[0]["actor"] == "operator"
        assert listed[0]["details"] == {}
        assert client.get("/api/admin/audit-logs/0").status_code == 404

        record = path.read_bytes()
        path.write_bytes(record * 2)
        response = client.get(url)
        assert response.status_code == 503
        assert response.json()["source_status"] == "ambiguous_receipt"
        path.write_bytes(record + b"{")
        response = client.get(url)
        assert response.status_code == 503
        assert response.json()["source_status"] == "partial"
        path.unlink()
        assert client.get(url).status_code == 503
        path.write_bytes(record)
        with get_host_db() as db:
            db.get(User, user_id).tier = "enterprise"
        assert client.get(url).status_code == 403
        assert manager.delete_session(session_id)
        assert client.get(url).status_code == 401


@pytest.mark.parametrize("suffix", ["", "?format=csv", "/1", "/ai_action_audit/1"])
def test_global_audit_requires_platform_scope(suffix, tmp_path, monkeypatch):
    from fastapi import FastAPI

    from app.fastapi_routes.domains.admin_audit.admin_audit_routes import router

    monkeypatch.setenv("AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    app = FastAPI()
    app.include_router(router)
    actor = SimpleNamespace(role="admin", tier="enterprise", tenant_id=17)
    app.dependency_overrides[get_logged_in_user] = lambda: actor
    with TestClient(app) as client:
        assert client.get("/api/admin/audit-logs" + suffix).status_code == 403


def test_admin_sql_audit_read_uses_exact_host_source(tmp_path, monkeypatch):
    from contextlib import contextmanager

    from fastapi import FastAPI
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import Session

    from app.domain.shared_services.ai_action_audit_service import (
        ensure_ai_action_audit_table,
        write_ai_action,
    )
    from app.fastapi_routes.domains.admin_audit.admin_audit_routes import router

    engine = create_engine("sqlite:///" + str(tmp_path / "audit.db"))
    ensure_ai_action_audit_table(engine)

    @contextmanager
    def database():
        with Session(engine) as db, db.begin():
            yield db

    monkeypatch.setattr("app.db.session.get_host_db", database)
    with database() as db:
        receipt = write_ai_action(
            db,
            "4",
            "approval.submit_ai_workflow",
            {"request_no": "approved", "api_key": "not-returned"},
            return_id=True,
        )
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_logged_in_user] = lambda: SimpleNamespace(
        role="admin", tier="admin", tenant_id=None
    )
    with TestClient(app) as reader:
        path = "/api/admin/audit-logs/" + receipt.replace(":", "/")
        body = reader.get(path).json()
        assert body["audit_id"] == receipt
        assert body["data"]["payload"] == {"request_no": "approved"}
        assert reader.get("/api/admin/audit-logs/ai_action_audit/999").status_code == 404
        with database() as db:
            db.execute(text("DROP TABLE ai_action_audit"))
        assert reader.get(path).status_code == 503
    engine.dispose()
