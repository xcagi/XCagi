"""员工触发器：事件匹配与 publish_employee_task_failed。"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from app.application.employee_runtime import triggers as trig
from app.domain.employee.events import (
    EVENT_COVERAGE_MISSED,
    EVENT_QUALITY_FAILED,
    EVENT_TASK_FAILED,
)
from app.domain.employee.trigger_binding import TriggerBinding
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor

BINDING = TriggerBinding("emp-a", (EVENT_TASK_FAILED, EVENT_QUALITY_FAILED, EVENT_COVERAGE_MISSED))


@pytest.fixture(autouse=True)
def _clear_active_subs():
    trig._ACTIVE_SUBSCRIPTIONS.clear()
    yield
    trig._ACTIVE_SUBSCRIPTIONS.clear()


class TestEventMatchesEmployee:
    def test_empty_payload_matches(self):
        ev = SimpleNamespace(payload={})
        assert trig._event_matches_employee(ev, "emp-1") is True

    def test_matching_employee_id(self):
        ev = SimpleNamespace(payload={"employee_id": "emp-1"})
        assert trig._event_matches_employee(ev, "emp-1") is True

    def test_other_employee_blocked(self):
        ev = SimpleNamespace(payload={"employee_id": "emp-2"})
        assert trig._event_matches_employee(ev, "emp-1") is False

    def test_target_employee_alias(self):
        ev = SimpleNamespace(payload={"target_employee": "emp-1"})
        assert trig._event_matches_employee(ev, "emp-1") is True


def test_publish_employee_task_failed_success():
    bus = MagicMock()
    bus.publish.return_value = True
    with patch("app.neuro_bus.bus.get_neuro_bus", return_value=bus):
        ok = trig.publish_employee_task_failed("emp-a", task="t", message="m")
    assert ok is True
    event = bus.publish.call_args[0][0]
    assert event.event_type == EVENT_TASK_FAILED
    assert event.payload["employee_id"] == "emp-a"
    assert event.payload["origin_employee_id"] == "emp-a"


def test_task_failed_handler_skips_own_failure_event():
    employee_cls = MagicMock()
    record_trigger = MagicMock()
    event = SimpleNamespace(
        event_type=EVENT_TASK_FAILED,
        payload={"employee_id": "emp-a", "origin_employee_id": "emp-a"},
    )

    with (
        patch("app.application.employee_runtime.agent.EmployeeAgent", employee_cls),
        patch(
            "app.application.employee_runtime.metrics.record_employee_trigger",
            record_trigger,
        ),
    ):
        trig._make_handler("emp-a", BINDING)(event)

    employee_cls.assert_not_called()
    record_trigger.assert_not_called()


def test_task_failed_handler_skips_non_retryable_event():
    employee_cls = MagicMock()
    record_trigger = MagicMock()
    event = SimpleNamespace(
        event_type=EVENT_TASK_FAILED,
        payload={
            "employee_id": "emp-a",
            "origin_employee_id": "upstream-employee",
            "retryable": False,
        },
    )

    with (
        patch("app.application.employee_runtime.agent.EmployeeAgent", employee_cls),
        patch(
            "app.application.employee_runtime.metrics.record_employee_trigger",
            record_trigger,
        ),
    ):
        trig._make_handler("emp-a", BINDING)(event)

    employee_cls.assert_not_called()
    record_trigger.assert_not_called()


@pytest.mark.parametrize("event_type", BINDING.event_types)
def test_bound_event_replays_original_agent_approval(monkeypatch, trusted_actor, event_type):
    import importlib.util
    from pathlib import Path

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.application.agent_orchestrator import SQLAlchemyAgentRunRepository
    from app.db.models.agent import AgentRunRecord, AgentTaskRecord
    from app.db.models.neuro_event_log import NeuroEventLog
    from app.db.models.user import Session
    from app.neuro_bus import application_neuro_bridge as bridge
    from app.neuro_bus.events.events_base import NeuroEvent

    actor = trusted_actor(user_id=17, tenant_id=7, role="admin")
    other = trusted_actor(user_id=18, tenant_id=8, role="admin")
    factory = actor.factory
    repository = SQLAlchemyAgentRunRepository(session_factory=factory, auto_create=False)
    monkeypatch.setattr(
        "app.application.agent_orchestrator.orchestrator.get_agent_run_repository",
        lambda: repository,
    )
    pack = {
        "pack_id": "emp-a",
        "manifest": {
            "triggers": {"on_error": True, "on_quality_fail": True, "on_coverage_miss": True}
        },
    }
    monkeypatch.setattr(trig, "list_installed_pack_records", lambda: [pack])
    monkeypatch.setattr(bridge, "_stack_on", lambda: True)
    wire = []

    def publish(kind, body, domain):
        wire.append(NeuroEvent(kind, body))
        return True

    monkeypatch.setattr(bridge, "_publish", publish)
    source = (
        Path(__file__).resolve().parents[2]
        / "mods/bridge/xcagi-neuro-bus-bridge/backend/blueprints.py"
    )
    spec = importlib.util.spec_from_file_location("neurobus_trigger_blueprints", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    app = FastAPI()
    module.register_fastapi_routes(app, "xcagi-neuro-bus-bridge")
    client = TestClient(app)
    endpoint = "/api/mod/xcagi-neuro-bus-bridge/events/publish"

    def submit(inputs, headers):
        return client.post(
            endpoint, json={"event_type": event_type, "payload": inputs}, headers=headers
        )

    payload = {
        "employee_id": "emp-a",
        "task": "repair upstream",
        "tenant_id": 99,
        "user_id": 987,
        "approved_write": True,
        "workspace_root": "/outside",
    }
    assert submit(payload, {}).status_code == 401
    assert submit(payload, actor.headers).status_code == 200
    original = wire[-1]
    assert "_actor_authorization" not in original.payload
    with factory() as db:
        stored = db.query(NeuroEventLog).filter_by(source="employee_trigger").one().payload
        for secret in (
            actor.session_id,
            actor.context["_actor_authorization"]["proof"],
            "_actor_authorization",
            "_credential_authorization",
            "_mod_authorization",
        ):
            assert secret not in stored
    handler = trig._make_handler("emp-a", BINDING)
    handler(NeuroEvent(event_type, payload.copy()))
    handler(NeuroEvent(event_type, {**payload, trig.EVENT_RECEIPT: 1}))
    handler(NeuroEvent(event_type, {**original.payload, "task": "changed task"}))
    pack["manifest"]["version"] = "changed"
    handler(original)
    del pack["manifest"]["version"]
    with factory() as db:
        assert db.query(AgentRunRecord).count() == 0
    with patch(
        "app.application.employee_runtime.agent.EmployeeAgent.run",
        side_effect=AssertionError("direct trigger execution"),
    ):
        handler(original)
        handler(NeuroEvent.from_dict(original.to_dict()))
    with factory() as db:
        assert db.query(AgentTaskRecord).count() == db.query(AgentRunRecord).count() == 1
        run = repository.get(db.query(AgentRunRecord.run_id).scalar())
        assert run.status == "waiting_user" and run.user_id == "17" and not run.tool_calls
        assert len(run.steps) == 1 and (run.steps[0].tool_id, run.steps[0].action) == (
            "employee",
            "execute",
        )
        context = run.metadata["runtime_context"]
        assert str(context["tenant_id"]) == "7" and context["workspace_root"] != "/outside"
        assert (
            not {"tenant_id", "user_id", "approved_write", "workspace_root"}
            & run.steps[0].params["input"].keys()
        )
    # A different publisher cannot select the first owner's source.
    assert submit(original.payload, other.headers).status_code == 200
    assert wire[-1].payload[trig.EVENT_RECEIPT] != original.payload[trig.EVENT_RECEIPT]
    handler(wire[-1])
    with factory() as db:
        assert db.query(AgentRunRecord).count() == 2
        assert {str(r.user_id) for r in db.query(AgentRunRecord)} == {"17", "18"}
    assert submit(payload, actor.headers).status_code == 200
    with factory.begin() as db:
        db.delete(db.get(Session, actor.session_row_id))
    handler(wire[-1])
    handler(original)
    with factory() as db:
        assert db.query(AgentRunRecord).count() == 2


def test_trigger_rechecks_original_mod_and_requires_a_delegated_task(monkeypatch, trusted_actor):
    from app.application.agent_orchestrator import SQLAlchemyAgentRunRepository
    from app.db.models.agent import AgentRunRecord
    from app.db.models.neuro_event_log import NeuroEventLog
    from app.db.models.user import Session
    from app.infrastructure.auth.agent_mod_scope import AgentModAuthorizationError
    from app.neuro_bus.events.events_base import NeuroEvent

    actor = trusted_actor(user_id=13, tenant_id=7, role="admin", mod_id="private-trigger-mod")
    repository = SQLAlchemyAgentRunRepository(session_factory=actor.factory, auto_create=False)
    monkeypatch.setattr(
        "app.application.agent_orchestrator.orchestrator.get_agent_run_repository",
        lambda: repository,
    )
    pack = {"pack_id": "emp-a", "manifest": {"triggers": {"on_error": True}}}
    monkeypatch.setattr(trig, "list_installed_pack_records", lambda: [pack])
    data = {"task": "verify failed import"}
    denied = {**actor.context, "_credential_authorization": {"credential_id": "private-marker"}}
    with pytest.raises(AgentModAuthorizationError):
        trig.bind_employee_event(EVENT_TASK_FAILED, data, denied)
    # An internal actor cannot silently upgrade a delegated callback to broad host scope.
    without_parent = trig.bind_employee_event(
        EVENT_TASK_FAILED, data, {**denied, "run_id": "missing"}
    )
    monkeypatch.setattr(
        "app.application.agent_orchestrator.run_repository.get_agent_run_repository",
        lambda: repository,
    )
    handle = trig._make_handler("emp-a", BINDING)
    handle(NeuroEvent(EVENT_TASK_FAILED, without_parent))
    first = trig.bind_employee_event(EVENT_TASK_FAILED, data, actor.context)
    next_event = trig.bind_employee_event(EVENT_TASK_FAILED, data, actor.context)
    handle(NeuroEvent(EVENT_TASK_FAILED, first))
    with actor.factory.begin() as db:
        assert db.query(AgentRunRecord).count() == 1
        for row in db.query(NeuroEventLog).filter_by(source="employee_trigger"):
            assert actor.session_id not in row.payload and "private-marker" not in row.payload
        db.get(Session, actor.session_row_id).entitled_mod_ids_json = "[]"
    handle(NeuroEvent(EVENT_TASK_FAILED, next_event))
    with actor.factory() as db:
        assert db.query(AgentRunRecord).count() == 1


def test_publish_employee_task_failed_bus_unavailable():
    with patch("app.neuro_bus.bus.get_neuro_bus", side_effect=RuntimeError("no bus")):
        assert trig.publish_employee_task_failed("emp-a") is False


def test_refresh_employee_triggers_no_bus():
    with patch("app.neuro_bus.bus.get_neuro_bus", side_effect=ConnectionError("down")):
        out = trig.refresh_employee_triggers()
    assert out["registered"] == []
    assert "error" in out


def test_refresh_employee_triggers_registers(monkeypatch: pytest.MonkeyPatch):
    bus = MagicMock()
    bus.subscribe.return_value = "sub-1"
    pack = {
        "pack_id": "test-emp",
        "manifest": {"triggers": {"on_error": True}},
    }
    with (
        patch("app.neuro_bus.bus.get_neuro_bus", return_value=bus),
        patch(
            "app.application.employee_runtime.triggers.list_installed_pack_records",
            return_value=[pack],
        ),
    ):
        out = trig.refresh_employee_triggers()
    assert out["active_employees"] == ["test-emp"]
    assert any(r["event_type"] == EVENT_TASK_FAILED for r in out["registered"])


@pytest.mark.parametrize("level", [None, True, "4", 3, 7])
def test_invalid_explicit_autonomy_level_disables_trigger(level):
    binding = TriggerBinding.from_manifest(
        "emp-a", {"triggers": {"on_error": True, "required_autonomy_level": level}}
    )
    assert not binding.active


def test_enterprise_subscription_requires_explicit_trusted_business_pack(monkeypatch):
    from app.mod_sdk import product_plane

    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "enterprise")
    monkeypatch.setattr(
        product_plane, "is_control_plane_employee", lambda eid, manifest: eid == "daily-orchestrator"
    )
    monkeypatch.setattr(
        trig, "verify_direct_python_pack_trust", lambda path: (path == "/trusted", "test")
    )

    def record(eid, path, level=None):
        triggers = {"on_error": True}
        if level is not None:
            triggers["required_autonomy_level"] = level
        return {"pack_id": eid, "pack_dir": path, "manifest": {"triggers": triggers}}

    packs = [
        record("daily-orchestrator", "/trusted", 4),
        record("legacy", "/trusted"),
        record("unsigned", "/untrusted", 4),
        record("business", "/trusted", 5),
    ]
    monkeypatch.setattr(trig, "list_installed_pack_records", lambda: packs)
    assert set(trig._trigger_recipient_bindings(EVENT_TASK_FAILED, {})) == {"business"}
    bus = MagicMock()
    with patch("app.neuro_bus.bus.get_neuro_bus", return_value=bus):
        assert trig.refresh_employee_triggers()["active_employees"] == ["business"]
        packs.pop()
        assert trig.refresh_employee_triggers()["active_employees"] == []
        bus.unsubscribe.assert_called_once()


@pytest.mark.parametrize("level", [4, 5, 6])
def test_enterprise_event_admission_uses_current_certification_before_sql_dispatch(
    monkeypatch, trusted_actor, level
):
    from app.application import tenant_workspace_prefs as prefs
    from app.application.agent_orchestrator import SQLAlchemyAgentRunRepository
    from app.db.models.agent import AgentRunRecord, AgentTaskRecord
    from app.db.models.tenant import Tenant
    from app.mod_sdk import product_plane
    from app.neuro_bus.events.events_base import NeuroEvent

    actor = trusted_actor(user_id=17, tenant_id=7)
    with actor.factory.begin() as db:
        db.add(Tenant(
            id=7, code="event-life", owner_user_id=actor.user_id, plan_id="saas-permanent-standard"
        ))
    original_life = prefs.workspace_life_identity(actor.user_id)
    repository = SQLAlchemyAgentRunRepository(session_factory=actor.factory, auto_create=False)
    monkeypatch.setattr(
        "app.application.agent_orchestrator.orchestrator.get_agent_run_repository",
        lambda: repository,
    )
    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "enterprise")
    monkeypatch.setattr(product_plane, "is_control_plane_employee", lambda *args: False)
    monkeypatch.setattr(trig, "verify_direct_python_pack_trust", lambda path: (True, "test"))
    pack = {
        "pack_id": "emp-a",
        "pack_dir": "/trusted",
        "manifest": {"triggers": {"on_error": True, "required_autonomy_level": level}},
    }
    monkeypatch.setattr(trig, "list_installed_pack_records", lambda: [pack])
    prefs.patch_workspace_prefs("tenant:7", {prefs.ENTERPRISE_LEVEL_KEY: level})
    gate = MagicMock(return_value=None)
    monkeypatch.setattr(prefs, "_host_verified_autonomy_level", gate)
    payload = {"employee_id": "emp-a", "task": "review a failure", "required_autonomy_level": 1}
    event = NeuroEvent(
        EVENT_TASK_FAILED, trig.bind_employee_event(EVENT_TASK_FAILED, payload, actor.context)
    )
    handle = trig._make_handler("emp-a", BINDING)
    handle(event)
    gate.assert_called_once()
    with actor.factory() as db:
        assert db.query(AgentRunRecord).count() == 0
    gate.return_value = level
    with patch(
        "app.application.employee_runtime.agent.EmployeeAgent.run",
        side_effect=AssertionError("direct trigger execution"),
    ):
        handle(event)
        handle(event)
    with actor.factory() as db:
        assert db.query(AgentTaskRecord).count() == db.query(AgentRunRecord).count() == 1
        run = repository.get(db.query(AgentRunRecord.run_id).scalar())
        assert run.status == "waiting_user" and not run.tool_calls
    from app.application.agent_orchestrator.runtime_context import (
        RuntimeContextOwnershipError,
        merge_runtime_context,
    )
    from app.application.agent_orchestrator.tool_permission import actor_tool_denial

    queued = run.metadata["runtime_context"]
    params = run.steps[0].params
    policy = queued["_employee_event_binding"]
    assert policy["employee_id"] == "emp-a"
    assert policy["life_id"] == original_life["life_id"]
    assert actor_tool_denial("employee", "execute", queued, params) is None
    with pytest.raises(RuntimeContextOwnershipError):
        merge_runtime_context(run, {"_employee_event_binding": None})
    assert trig.recheck_employee_event_admission(run)
    gate.return_value = None
    assert not trig.recheck_employee_event_admission(run)
    assert actor_tool_denial("employee", "execute", queued, params)["reason"] == (
        "employee_event_authority_changed"
    )
    gate.return_value = level
    assert trig.recheck_employee_event_admission(run)
    # Same tenant, account, grant and manifest. An older task belongs to its original life.
    with monkeypatch.context() as changed_identity:
        from uuid import uuid4

        other_life = {**original_life, "life_id": str(uuid4())}
        changed_identity.setattr(prefs, "workspace_life_identity", lambda _: other_life)
        assert not trig.recheck_employee_event_admission(run)
        assert actor_tool_denial("employee", "execute", queued, params)["reason"] == (
            "employee_event_authority_changed"
        )
    # A change while the verifier is reading must also invalidate that decision.
    with monkeypatch.context() as during_verification:
        def verify_and_rotate(*args):
            during_verification.setattr(prefs, "workspace_life_identity", lambda _: other_life)
            return level

        during_verification.setattr(prefs, "_host_verified_autonomy_level", verify_and_rotate)
        assert not trig.recheck_employee_event_admission(run)
    assert trig.recheck_employee_event_admission(run)
    with monkeypatch.context() as old_record:
        old_record.delitem(policy, "life_id")
        assert not trig.recheck_employee_event_admission(run)
    pack["manifest"]["triggers"]["required_autonomy_level"] = 6 if level != 6 else 5
    assert not trig.recheck_employee_event_admission(run)
    assert actor_tool_denial("employee", "execute", queued, params)["reason"] == (
        "employee_event_authority_changed"
    )
    handle(event)
    new_event = NeuroEvent(
        EVENT_TASK_FAILED, trig.bind_employee_event(EVENT_TASK_FAILED, payload, actor.context)
    )
    with monkeypatch.context() as changed_identity:
        changed_identity.setattr(prefs, "workspace_life_identity", lambda _: other_life)
        handle(new_event)
    monkeypatch.setattr(prefs, "workspace_life_identity", lambda _: {**original_life, "tenant_id": 8})
    handle(new_event)
    with actor.factory() as db:
        assert db.query(AgentRunRecord).count() == 1


def test_internal_failure_publisher_dispatches_only_other_subscribed_employees(
    monkeypatch, trusted_actor
):
    from app.application.agent_orchestrator import SQLAlchemyAgentRunRepository
    from app.db.models.agent import AgentRunRecord
    from app.mod_sdk import product_plane

    actor = trusted_actor(user_id=17, tenant_id=7, role="admin")
    repository = SQLAlchemyAgentRunRepository(session_factory=actor.factory, auto_create=False)
    monkeypatch.setattr(
        "app.application.agent_orchestrator.orchestrator.get_agent_run_repository",
        lambda: repository,
    )
    monkeypatch.setattr(product_plane, "automatic_employee_runtime_enabled", lambda: True)
    packs = [
        {"pack_id": eid, "manifest": {"triggers": {"on_error": True}}}
        for eid in ("failed-worker", "repair-worker")
    ]
    monkeypatch.setattr(trig, "list_installed_pack_records", lambda: packs)
    bus = MagicMock()
    bus.publish.return_value = True
    with patch("app.neuro_bus.bus.get_neuro_bus", return_value=bus):
        assert trig.publish_employee_task_failed(
            "failed-worker", task="repair original task", runtime_context=actor.context
        )
    event = bus.publish.call_args.args[0]
    assert event.payload["origin_employee_id"] == "failed-worker"
    assert not trig._event_matches_employee(event, "failed-worker")
    assert trig._event_matches_employee(event, "repair-worker")
    for eid in ("failed-worker", "repair-worker", "repair-worker"):
        trig._make_handler(eid, TriggerBinding(eid, (EVENT_TASK_FAILED,)))(event)
    with actor.factory() as db:
        assert db.query(AgentRunRecord).count() == 1
        run = repository.get(db.query(AgentRunRecord.run_id).scalar())
        assert run.steps[0].params["employee_id"] == "repair-worker"
        assert run.status == "waiting_user" and not run.tool_calls
    assert trig.recheck_employee_event_admission(run)


def test_failure_recipient_filters_explicit_target_and_non_retryable():
    body = {"employee_id": "failed", "origin_employee_id": "failed", "target_employee": "repair"}
    assert not trig._event_recipient_matches(EVENT_TASK_FAILED, body, "failed")
    assert trig._event_recipient_matches(EVENT_TASK_FAILED, body, "repair")
    assert not trig._event_recipient_matches(EVENT_TASK_FAILED, body, "other")
    body["retryable"] = False
    assert not trig._event_recipient_matches(EVENT_TASK_FAILED, body, "repair")


def test_continuation_cannot_change_frozen_employee_event_policy():
    from app.application.agent_orchestrator.run_models import AgentRun
    from app.application.agent_orchestrator.runtime_context import (
        RuntimeContextOwnershipError,
        merge_runtime_context,
        without_runtime_identity,
    )

    policy = {"employee_id": "repair-worker", "required_autonomy_level": 4}
    run = AgentRun(user_id="17", message="repair")
    run.metadata["runtime_context"] = {"_employee_event_binding": policy}
    with pytest.raises(RuntimeContextOwnershipError):
        merge_runtime_context(run, {"_employee_event_binding": None})
    assert merge_runtime_context(run, {})["_employee_event_binding"] == policy
    assert "_employee_event_binding" not in without_runtime_identity(
        {"_employee_event_binding": policy}
    )


@pytest.mark.parametrize("bad", [-1, True, "1000", 1.5, None])
def test_event_budget_invalid_manifest_disables_subscription(bad):
    binding = TriggerBinding.from_manifest(
        "repair", {"triggers": {"on_error": True, "max_patch_budget_tokens": bad}}
    )
    assert not binding.active


def test_event_budget_uses_original_settlements_and_keeps_unresolved_reservations():
    from app.domain.employee.trigger_binding import (
        event_model_budget_remaining,
        event_repair_limits,
    )

    policy = {
        "max_patch_budget_tokens": 5000,
        "max_patch_steps": 3,
        "escalate_to_human": True,
    }
    assert event_repair_limits({"_employee_event_binding": policy}) == (5000, 3, True)
    requests = {
        "settled": {
            "state": "completed",
            "patch_token_reservation": 3000,
            "usage": {"total_tokens": 600},
        },
        "unresolved": {"state": "unknown", "patch_token_reservation": 3000},
    }
    assert event_model_budget_remaining(5000, requests) == 1400
    requests["unresolved"]["state"] = "completed"
    requests["unresolved"]["usage"] = {"total_tokens": 200}
    assert event_model_budget_remaining(5000, requests) == 4200
    with pytest.raises(ValueError, match="employee_event_budget_unverified"):
        event_model_budget_remaining(5000, {"old": {"state": "completed"}})


def test_event_budget_rejects_unmetered_model_admission():
    from app.infrastructure.llm.model_admission import admit_model_call, model_rate_limit_scope
    from starlette.exceptions import HTTPException

    policy = {"max_patch_budget_tokens": 5000}
    with model_rate_limit_scope({"_employee_event_binding": policy}):
        with model_rate_limit_scope({}):
            with pytest.raises(HTTPException, match="专项修复"):
                admit_model_call(object())
