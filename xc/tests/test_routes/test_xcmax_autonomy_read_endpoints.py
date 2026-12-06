"""Independent HTTP reads remain available after the console switched to the overview."""

import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db.models.user import Session as UserSession
from app.fastapi_routes.xcmax_admin import router
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


def test_admin_can_read_deploy_events_and_metrics_independently(
    trusted_actor, tmp_path, monkeypatch
):
    events = tmp_path / "events.jsonl"
    events.write_text('{"deploy_id":"older"}\n{"deploy_id":"latest","head_branch":"candidate"}\n')
    metrics = tmp_path / "metrics.jsonl"
    metrics.write_text(
        json.dumps({"snapshot_date": "2026-11-01", "window_days": 30, "total": 13}) + "\n"
    )
    monkeypatch.setenv("XCAGI_DEPLOY_EVENTS_PATH", str(events))
    monkeypatch.setenv("XCAGI_AUTONOMY_METRICS_LOG_PATH", str(metrics))
    monkeypatch.setenv("XCAGI_AUTONOMY_AUDIT_DB_PATH", str(tmp_path / "audit.db"))
    monkeypatch.setenv("XCAGI_AUTONOMY_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("XCAGI_AUTONOMY_BOUNDARIES_PATH", str(tmp_path / "boundaries.json"))

    admin = trusted_actor(role="admin", tier="admin", tenant_id=None)
    ordinary = trusted_actor(role="user", tier="enterprise")
    with admin.factory.begin() as db:
        session = db.get(UserSession, admin.session_row_id)
        session.account_kind, session.market_is_admin = "admin", True

    app = FastAPI()
    app.include_router(router)
    deploy_url = "/api/xcmax/admin/autonomy/deploy-events"
    metrics_url = "/api/xcmax/admin/autonomy/operating-metrics"
    with TestClient(app) as client:
        for url in (deploy_url, metrics_url):
            assert client.get(url).status_code == 401
            assert client.get(url, headers=ordinary.headers).status_code == 403

        deploy = client.get(deploy_url, headers=admin.headers, params={"limit": 1})
        assert deploy.status_code == 200
        data = deploy.json()
        assert data["ok"] and data["count"] == 1 and data["next_cursor"] == "latest"
        assert data["items"][0]["head_branch"] == "candidate"

        report = client.get(metrics_url, headers=admin.headers)
        assert report.status_code == 200
        data = report.json()
        assert data["ok"] and set(data["windows"]) == {"30", "90"}
        assert data["veto_rate_trend_30d"][-1]["action_count"] == 13
