"""管理员审计日志 API。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.infrastructure.auth.dependencies import get_logged_in_user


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
        return SimpleNamespace(id=1, username="admin", role="admin")

    client.app.dependency_overrides[get_logged_in_user] = _fake_admin
    try:
        resp = client.get("/api/admin/audit-logs?format=csv&limit=10")
        assert resp.status_code == 200, resp.text
        assert "text/csv" in resp.headers.get("content-type", "")
        assert "auth_login" in resp.text
    finally:
        client.app.dependency_overrides.pop(get_logged_in_user, None)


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
        return SimpleNamespace(id=1, username="admin", role="admin")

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



def test_admin_audit_csv_refuses_incomplete_source(client, tmp_path, monkeypatch):
    path = tmp_path / "audit.jsonl"
    path.write_text('{"action":"valid"}\n{broken', encoding="utf-8")
    monkeypatch.setenv("AUDIT_LOG_PATH", str(path))
    client.app.dependency_overrides[get_logged_in_user] = lambda: SimpleNamespace(
        id=1, username="admin", role="admin"
    )
    try:
        listed = client.get("/api/admin/audit-logs")
        assert listed.json()["data"]["source_status"] == "partial"
        exported = client.get("/api/admin/audit-logs?format=csv")
        assert exported.status_code == 503
    finally:
        client.app.dependency_overrides.pop(get_logged_in_user, None)
