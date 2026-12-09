"""A restricted observation must never become a primary-display observation."""

import pytest
from filelock import FileLock

from app.application.agent_orchestrator.tool_spec import validate_tool_call
from app.application.computer_use import ComputerUseService
from app.application.workflow.workflow_types import PlanGraph, WorkflowNode
from app.db.models.user import Session
from app.infrastructure.auth.agent_mod_scope import bind_agent_actor_scope
from tests.fixtures.computer_use_runtime import agent_setup as agent_setup
from tests.fixtures.computer_use_runtime import trusted_actor as trusted_actor
from tests.test_application.test_authenticated_principal_propagation import sessions as sessions


@pytest.fixture
def scoped_host(sessions, tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
    monkeypatch.setenv("XCAGI_COMPUTER_USE_ENABLED", "1")
    monkeypatch.setenv("XCAGI_COMPUTER_USE_USER_ID", "71")
    monkeypatch.setenv("XCAGI_COMPUTER_USE_TENANT_ID", "7")
    host = ComputerUseService(tmp_path / "device", profile_path=tmp_path / "profiles.json")

    def reject_display():
        pytest.fail("the primary-display adapter must not be opened for restricted observation")

    monkeypatch.setattr(host, "_desktop", reject_display)
    assert host.register_profile({"app_id": "erp", "mac_bundle_id": "example.test.ERP"})["success"]
    context = {
        "user_id": "71",
        "tenant_id": "7",
        "_actor_authorization": bind_agent_actor_scope(session_id="valid", user_id="71"),
    }
    return host, context


@pytest.mark.parametrize(
    "options",
    [
        {},
        {"include_controls": True},
        {"grounding_query": "订单"},
        {"grounding_mode": "visual", "grounding_query": "保存按钮"},
    ],
)
def test_registered_app_is_blocked_without_reading_the_screen(scoped_host, options):
    host, context = scoped_host
    params = {"app_id": "erp", **options}
    assert validate_tool_call("desktop_automation", "computer_observe", params).ok
    result = host.invoke("computer_observe", params, context)
    assert result["error_code"] == "computer_application_capture_unsupported"
    assert result["status"] == "blocked" and not result["success"] and not result["verified"]
    assert (
        not result["retryable"]
        and not {"snapshot_id", "data_url", "native_controls", "grounding"} & result.keys()
    )
    assert not list(host.root.rglob("observation-*.json"))
    assert host.invoke("computer_status", {}, context)["application_capture_supported"] is False


def test_restricted_observe_requires_the_host_profile_identity_and_device_lock(
    scoped_host, monkeypatch
):
    host, context = scoped_host
    params = {"app_id": "erp"}
    assert (
        host.invoke("computer_observe", {"app_id": "missing"}, context)["error_code"]
        == "desktop_profile_not_found"
    )
    for bad in [None, "", "ERP", {"mac_bundle_id": "example.test.ERP"}]:
        assert (
            host.invoke("computer_observe", {"app_id": bad}, context)["error_code"]
            == "computer_params_invalid"
        )
    with FileLock(str(host.root / "device.lock")):
        assert host.invoke("computer_observe", params, context)["error_code"] == "computer_busy"
    for key, value in [("tenant_id", "8"), ("_actor_authorization", {})]:
        assert (
            host.invoke("computer_observe", params, {**context, key: value})["error_code"]
            == "computer_permission_denied"
        )
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "0")
    assert (
        host.invoke("computer_observe", params, context)["error_code"]
        == "computer_permission_denied"
    )
    monkeypatch.setenv("XCAGI_COMPUTER_USE_ENABLED", "0")
    assert host.invoke("computer_observe", params, context)["error_code"] == "computer_use_disabled"


def test_revoked_actor_cannot_request_registered_profile(scoped_host, sessions):
    host, context = scoped_host
    with sessions() as db:
        db.query(Session).filter_by(session_id="valid").delete()
        db.commit()
    assert (
        host.invoke("computer_observe", {"app_id": "erp"}, context)["error_code"]
        == "computer_permission_denied"
    )
    assert not list(host.root.rglob("observation-*.json"))


def test_registered_agent_records_the_scoped_refusal(agent_setup, monkeypatch, tmp_path):
    agent, repository, context = agent_setup
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")

    def reject_display(_service):
        pytest.fail("the restricted agent call reached the primary-display adapter")

    monkeypatch.setattr(ComputerUseService, "_desktop", reject_display)
    assert ComputerUseService().register_profile(
        {"app_id": "erp", "mac_bundle_id": "example.test.ERP"}
    )["success"]
    params = {
        "app_id": "erp",
        "include_controls": True,
        "grounding_query": "保存",
        "grounding_mode": "visual",
    }
    plan = PlanGraph(
        "scoped-observation",
        "synthetic ERP observation",
        nodes=[
            WorkflowNode(
                "observe",
                "desktop_automation",
                "computer_observe",
                params,
                risk="low",
                idempotent=False,
            )
        ],
    )
    waiting = agent.start_run_from_plan(
        user_id="7", message="只查看合成 ERP 应用", plan=plan, runtime_context=context
    )
    agent.continue_run(
        waiting.run_id, approved_by="reviewer", approved_step_id=waiting.steps[0].step_id
    )
    stored = repository.get(waiting.run_id)
    assert stored.status == "blocked"
    (call,) = stored.tool_calls
    assert call.params == params and call.output["status"] == "blocked"
    assert call.output["error_code"] == "computer_application_capture_unsupported"
    assert not {"data_url", "snapshot_id", "native_controls", "grounding"} & call.output.keys()
    assert not list(tmp_path.rglob("observation-*.json"))
