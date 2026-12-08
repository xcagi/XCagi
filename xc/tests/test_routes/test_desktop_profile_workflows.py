"""Desktop profile workflows share the Agent task and approval receipt."""

import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.application.agent_orchestrator import InMemoryAgentRunRepository
from app.fastapi_routes.desktop_automation import router
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


def test_open_app_http_reuses_pending_task_identity(monkeypatch, trusted_actor):
    repo = InMemoryAgentRunRepository()
    monkeypatch.setattr(
        "app.application.agent_orchestrator.orchestrator.get_agent_run_repository", lambda: repo
    )
    actor = trusted_actor(role="desktop-operator", permissions=["tool.desktop_automation.open_app"])
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app, headers=actor.headers)
    path = "/api/desktop/automation/workflow/run"
    body = {"app_id": "textedit", "workflow": "open_app", "driver": "mac"}

    missing = client.post(path, json=body)
    assert missing.status_code == 400
    assert missing.json()["error_code"] == "task_identity_required"

    headers = {"Idempotency-Key": "desktop-approval-1"}
    submitted = client.post(path, json=body, headers=headers)
    assert submitted.status_code == 202, submitted.json()
    receipt = submitted.json()
    assert receipt["success"] is False
    assert receipt["pending_approval"] is True
    assert receipt["data"] == {"success": False, "error": receipt["message"]}
    assert receipt["approval_request_id"]
    assert receipt["request_id"] == headers["Idempotency-Key"]
    run = repo.get(receipt["run_id"])
    assert run is not None and run.status == "waiting_user"
    assert run.steps[0].action == "open_app"
    assert run.steps[0].params == {"app_id": "textedit"}
    assert run.tool_calls == []

    repeated = client.post(path, json=body, headers=headers)
    assert repeated.status_code == 202, repeated.json()
    assert repeated.json()["run_id"] == receipt["run_id"]
    assert repeated.json()["approval_request_id"] == receipt["approval_request_id"]
    assert repeated.json()["deduplicated"] is True
    conflict = client.post(path, json={**body, "app_id": "finder"}, headers=headers)
    assert conflict.status_code == 409
    assert conflict.json()["error_code"] == "task_idempotency_conflict"


@pytest.mark.parametrize("changed", [False, True], ids=["stopped", "changed-during-readback"])
def test_http_app_status_requires_consistent_readback(
    monkeypatch, trusted_actor, local_tools, changed
):
    from app.desktop_automation.drivers import MacDriver

    repo = InMemoryAgentRunRepository()
    monkeypatch.setattr(
        "app.application.agent_orchestrator.orchestrator.get_agent_run_repository", lambda: repo
    )
    observed = []
    monkeypatch.setattr(MacDriver, "is_available", lambda self: True)
    monkeypatch.setattr(MacDriver, "accessibility_trusted", lambda self: False)

    def running(self, bundle_id):
        observed.append(bundle_id)
        return changed and len(observed) > 1

    monkeypatch.setattr(MacDriver, "is_running", running)
    actor = trusted_actor(role="desktop-reader", permissions=["tool.desktop_automation.app_status"])
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app, headers=actor.headers)
    result = client.post(
        "/api/desktop/automation/workflow/run", json={"app_id": "finder", "workflow": "app_status"}
    )
    receipt = result.json()
    assert observed == ["com.apple.finder"] * 2
    if changed:
        assert result.status_code == 202, receipt
        assert receipt["error_code"] == "result_verification_required"
        assert receipt["success"] is False
        assert repo.get(receipt["run_id"]).status != "completed"
        return
    assert result.status_code == 200, receipt
    assert receipt["data"]["app_id"] == "finder"
    assert receipt["data"]["mac_bundle_id"] == "com.apple.finder"
    assert receipt["data"]["running"] is False
    assert receipt["success"] is True
    assert repo.get(receipt["run_id"]).status == "completed"


def test_registered_list_reads_current_profile_registry(monkeypatch, trusted_actor, local_tools):
    from app.fastapi_routes.tools_execute import router as tools_router

    repo = InMemoryAgentRunRepository()
    monkeypatch.setattr(
        "app.application.agent_orchestrator.orchestrator.get_agent_run_repository", lambda: repo
    )
    actor = trusted_actor(role="desktop-reader", permissions=["tool.desktop_automation.list"])
    app = FastAPI()
    app.include_router(tools_router)
    client = TestClient(app, headers=actor.headers)
    response = client.post(
        "/api/tools/execute", json={"tool_id": "desktop_automation", "action": "list", "params": {}}
    )
    receipt = response.json()
    assert response.status_code == 200, receipt
    assert any(profile["app_id"] == "finder" for profile in receipt["result"]["data"]["profiles"])
    run = repo.get(receipt["run_id"])
    assert run.status == "completed"
    check = run.tool_calls[0].metadata["verification"]["checks"][0]
    assert check["evidence"]["profiles_sha256"]
    assert check["evidence"]["business_effect_verified"] is False


def test_profile_changes_require_host_admin(tmp_path, monkeypatch, trusted_actor):
    path = tmp_path / "desktop_automation_profiles.json"
    monkeypatch.setattr("app.desktop_automation.profiles._default_path", lambda: path)
    app = FastAPI()
    app.include_router(router)
    reader = trusted_actor(role="desktop-reader", permissions=["tool.desktop_automation.list"])
    admin = trusted_actor(tier="admin")
    client = TestClient(app)
    endpoint = "/api/desktop/automation/profiles"
    profile = {
        "app_id": "inventory",
        "name": "Inventory",
        "mac_bundle_id": "com.example.inventory",
    }
    saved = client.post(endpoint, json={"profile": profile}, headers=admin.headers)
    assert saved.status_code == 200 and saved.json()["success"]
    original = path.read_bytes()
    replacement = {**profile, "mac_bundle_id": "com.example.other"}
    refused = client.post(endpoint, json={"profile": replacement}, headers=reader.headers)
    assert refused.status_code == 403
    assert path.read_bytes() == original
    reread = client.get(f"{endpoint}/inventory", headers=admin.headers)
    assert reread.status_code == 200
    assert reread.json()["data"]["mac_bundle_id"] == profile["mac_bundle_id"]


def test_unreadable_profile_file_returns_service_unavailable(tmp_path, monkeypatch, trusted_actor):
    path = tmp_path / "desktop_automation_profiles.json"
    path.write_text("{", encoding="utf-8")
    monkeypatch.setattr("app.desktop_automation.profiles._default_path", lambda: path)
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app, headers=trusted_actor(tier="admin").headers)
    base = "/api/desktop/automation"
    for response in (
        client.get(f"{base}/profiles"),
        client.get(f"{base}/profiles/finder"),
        client.get(f"{base}/status"),
        client.post(f"{base}/profiles", json={"profile": {"app_id": "calc"}}),
    ):
        assert response.status_code == 503, response.json()
        assert response.json()["error_code"] == "desktop_profiles_unavailable"
    assert path.read_text(encoding="utf-8") == "{"


def test_published_desktop_routes_match_runtime():
    app = FastAPI()
    app.include_router(router)
    runtime = app.openapi()["paths"]
    root = Path(__file__).resolve().parents[2]
    published = json.loads((root / "assets/contracts/openapi.json").read_text(encoding="utf-8"))
    assert {
        k: v for k, v in published["paths"].items() if k.startswith("/api/desktop/automation/")
    } == runtime
    assert set(runtime) == {
        "/api/desktop/automation/status",
        "/api/desktop/automation/profiles",
        "/api/desktop/automation/profiles/{app_id}",
        "/api/desktop/automation/workflow/run",
    }
