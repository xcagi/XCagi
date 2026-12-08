"""The management queue admits new reviews and replays native receipts from earlier hosts."""

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.fixtures.xiaox_http_runtime import runtime_entry as runtime_entry
from tests.test_application.test_admin_duty_dispatch import _platform_account

PACK_ROOT = Path(__file__).parents[1] / "mods_admin" / "_employees" / "top-architect"
EMPLOYEES = "/api/mod/top-architect/employees"
EMPLOYEE = EMPLOYEES + "/top-architect"
REVIEW = {
    "architecture": {
        "modules": [{"name": "api", "layer": "application"}],
        "dependencies": [],
        "allowed_dependencies": {"application": []},
    }
}


def client():
    from app.infrastructure.mods.mod_manager import import_mod_backend_py

    app = FastAPI()
    module = import_mod_backend_py(str(PACK_ROOT), "top-architect", "blueprints")
    module.register_fastapi_routes(app, "top-architect")
    return TestClient(app)


def test_top_architect_routes_and_discovery():
    with client() as api:
        assert set(api.get("/openapi.json").json()["paths"]) == {
            EMPLOYEES,
            EMPLOYEE + "/status",
            EMPLOYEE + "/run",
        }
        assert api.get(EMPLOYEES).json()["data"] == [
            {
                "id": "top-architect",
                "label": "顶级架构师员工",
                "summary": "确定性、只读的架构依赖边界审查",
            }
        ]
        assert api.get(EMPLOYEE + "/status").json()["data"] == {
            "employee_id": "top-architect",
            "status": "ready",
            "read_only": True,
        }
        assert api.post(EMPLOYEE + "/run", json=REVIEW).status_code == 401


@pytest.fixture
def admin_review(monkeypatch, tmp_path, trusted_actor):
    from app.application.agent_orchestrator import orchestrator, run_repository
    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository

    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    actor = trusted_actor(role="admin", tier="admin", tenant_id=None)
    repo = SQLAlchemyAgentRunRepository(session_factory=actor.factory)
    monkeypatch.setattr(orchestrator, "get_agent_run_repository", lambda: repo)
    monkeypatch.setattr(run_repository, "get_agent_run_repository", lambda: repo)
    return actor, repo


@pytest.fixture
def historical_review(monkeypatch, tmp_path):
    """Create a real pre-dispatch receipt using the old roster schema, then restore today's roster."""
    from app.mod_sdk import duty_roster

    # A legacy installation has the employee pack before it joins the management roster.
    config = tmp_path / "pre-management"
    config.mkdir()
    (config / "duty_roster.json").write_text('{"schema_version": 1, "areas": {}}')

    def publish(api, headers, inputs):
        with monkeypatch.context() as previous_host:
            previous_host.setattr(duty_roster, "resolve_fhd_config_dir", lambda: config)
            duty_roster.load_duty_roster_document.cache_clear()
            try:
                return api.post(EMPLOYEE + "/run", headers=headers, json=inputs)
            finally:
                duty_roster.load_duty_roster_document.cache_clear()

    return publish


def test_new_architecture_review_queues_and_replays_the_authorized_original(runtime_entry, monkeypatch):
    from app.db.models.user import Session as UserSession

    state = runtime_entry
    _platform_account(state)
    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "personal")
    headers = {**state.actor.headers, "Idempotency-Key": "architecture-review"}
    with client() as api:
        first = api.post(EMPLOYEE + "/run", headers=headers, json=REVIEW)
    assert first.status_code == 202, first.text
    receipt = first.json()
    assert receipt["success"] is False and receipt["execution_state"] == "queued", receipt
    parent = state.repository.get(receipt["run_id"])
    assert parent.intent == "xiaox.runtime" and parent.metadata["management_dispatch_sha256"]
    assert parent.metadata["_xiaox_input_data"]["employee_call"] == {
        "employee_id": "top-architect", "task": "top-architect", "input": REVIEW,
    }
    assert state.queue.get(parent.run_id).state == "queued"
    with client() as api:
        replay = api.post(EMPLOYEE + "/run", headers=headers, json=REVIEW).json()
        assert replay["deduplicated"] and replay["run_id"] == parent.run_id
        assert replay["success"] is False and replay["execution_state"] == "queued"
        assert api.post(EMPLOYEE + "/run", headers=headers, json={}).status_code == 409
        with state.actor.factory.begin() as db:
            db.delete(db.get(UserSession, state.actor.session_row_id))
        assert api.post(EMPLOYEE + "/run", headers=headers, json=REVIEW).status_code == 401


@pytest.mark.parametrize(
    "edges,expected", [([], "approved"), ([{"source": "api", "target": "missing"}], "rejected")]
)
def test_historical_pack_review_and_restart_returns_original_contract(
    admin_review, historical_review, edges, expected
):
    from app.db.models.agent import AgentRunRecord, AgentTaskRecord

    actor, repo = admin_review
    inputs = {"architecture": {**REVIEW["architecture"], "dependencies": edges}}
    with client() as api:
        response = historical_review(api, actor.headers, inputs)
    assert response.status_code == 200, response.text
    first = response.json()
    assert first["success"] and first["data"]["ok"], response.text
    result = first["data"]
    native_receipt = repo.get(first["run_id"]).final_output["admin_employee_receipt"]
    assert native_receipt["result"]["outputs"][0]["read_only"] is True
    assert native_receipt.get("independent_verified") is not True
    assert result["read_only"] and result["side_effects"] == []
    assert result["status"] == expected
    assert result["evidence"] == [
        "architecture.modules",
        "architecture.dependencies",
        "architecture.allowed_dependencies",
    ]
    assert len(result["violations"]) == len(result["priorities"]) == len(edges)
    if edges:
        assert result["violations"][0]["reason"] == "module_unknown"
        assert result["priorities"][0]["decision"] == "invert_or_remove_dependency"
    assert first["run_id"] and first["task_id"]
    with client() as api:
        replay = api.post(EMPLOYEE + "/run", headers=actor.headers, json=inputs)
    assert replay.status_code == 200, replay.text
    assert replay.json()["deduplicated"]
    assert replay.json()["data"] == result and replay.json()["run_id"] == first["run_id"]
    with actor.factory() as db:
        assert db.query(AgentRunRecord).count() == db.query(AgentTaskRecord).count() == 1
    run = repo.get(first["run_id"])
    assert run.status == "completed" and len(run.steps) == len(run.tool_calls) == 1


def test_historical_invalid_input_and_replay_preserve_native_error(admin_review, historical_review):
    from app.db.models.user import Session as UserSession

    actor, repo = admin_review
    headers = {**actor.headers, "Idempotency-Key": "review-input"}
    with client() as api:
        response = historical_review(api, headers, {})
        assert response.status_code == 200, response.text
        first = response.json()
        assert first["success"] is True and first["execution_state"] == "failed", response.text
        assert first["data"] == {
            "ok": False,
            "status": "failed",
            "summary": "architecture object is required",
            "error_code": "missing_architecture",
            "evidence": [],
            "read_only": True,
            "side_effects": [],
        }
        replay = api.post(EMPLOYEE + "/run", headers=headers, json={}).json()
        assert replay["deduplicated"] and replay["run_id"] == first["run_id"]
        assert replay["data"] == first["data"]
        conflict = api.post(EMPLOYEE + "/run", headers=headers, json=REVIEW)
        assert conflict.status_code == 409 and repo.get(first["run_id"]).status == "failed"
        with actor.factory.begin() as db:
            db.delete(db.get(UserSession, actor.session_row_id))
        assert api.post(EMPLOYEE + "/run", headers=headers, json={}).status_code == 401


@pytest.mark.parametrize(
    "changes,expected",
    [
        ({"status": "blocked"}, "completed"),
        ({"execution_state": "unknown"}, "unknown"),
        ({"requires_reconciliation": True}, "unknown"),
        ({"output": {"status": "unknown"}}, "unknown"),
        ({"status": "unknown"}, "unknown"),
        ({"pending_approval": True}, "waiting_approval"),
        ({"run_id": "original-child"}, "rejected"),
        ({"read_only": False}, "rejected"),
        ({"side_effects": ["write"]}, "rejected"),
        ({"effect": "unknown"}, "rejected"),
        ({"committed": True}, "rejected"),
        ({"execution": {"outcome": "unknown"}}, "unknown"),
    ],
)
def test_native_verdict_preserves_host_receipts(changes, expected):
    from app.application.agent_orchestrator.trace_payloads import _payload_status
    from app.domain.task_lifecycle.results import execution_result_pending_state

    native = {"ok": True, "status": "rejected", "read_only": True, "side_effects": [], **changes}
    handler = {"handler": "direct_python", "ok": True, "read_only": True, "output": native}
    result = {"handlers": ["direct_python"], "outputs": [handler]}
    assert (execution_result_pending_state(result) or _payload_status(result)) == expected


def test_native_read_only_claim_cannot_override_a_write_or_an_unsettled_parent():
    from app.application.agent_orchestrator.trace_payloads import _payload_status
    from app.domain.task_lifecycle.results import execution_result_pending_state

    native = {"ok": True, "status": "rejected", "read_only": True, "side_effects": []}
    handler = {"handler": "direct_python", "ok": True, "output": native}
    result = {"handlers": ["direct_python"], "outputs": [handler]}
    assert _payload_status(result) == "rejected"
    handler["read_only"] = True
    assert _payload_status({"output": handler}) == "rejected"
    assert execution_result_pending_state({**result, "requires_reconciliation": True}) == "unknown"
    uncertain = {"execution": {"outcome_unknown": True}}
    assert execution_result_pending_state({**result, **uncertain}) == "unknown"
    native["result"] = uncertain
    assert execution_result_pending_state(result) == "unknown"


def test_enterprise_desktop_cannot_run_control_plane_reviewer(runtime_entry, monkeypatch):
    state = runtime_entry
    _platform_account(state)
    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "enterprise")
    with client() as api:
        response = api.post(EMPLOYEE + "/run", headers=state.actor.headers, json=REVIEW)
    body = response.json()
    assert body["execution_state"] == "blocked" and body["success"] is False, body
    assert body["error_code"] == "employee_product_plane_blocked"
    assert "violations" not in body["data"]
    assert not state.repository.list_recent()
