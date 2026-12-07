"""Pending and unknown employee effects remain attached to their original admission."""

from __future__ import annotations

import json

import pytest

from app.application.admin_control import employee_run
from app.db.models.agent import AgentRunRecord, AgentTaskRecord
from app.db.models.employee_run_log import EmployeeRunLog
from tests.fixtures.admin_employee import admin_employee as admin_employee
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


@pytest.mark.parametrize(
    "state",
    ["queued", "waiting_approval", "waiting_input", "paused", "blocked", "unknown"],
)
def test_admin_pending_receipt_is_not_reexecuted_or_completed(admin_employee, state):
    entry = admin_employee
    entry.state.output = {
        "success": True,
        "summary": "pending",
        "execution_state": state,
    }
    with entry.client() as client:
        first = client.post("/employees/clerk/execute", json=entry.body).json()
        repeated = client.post("/employees/clerk/execute", json=entry.body).json()
        read = client.get(
            "/employees/clerk/runs", params={"idempotency_key": "stable-request"}
        ).json()
    assert not first["success"] and not repeated["success"] and not read["success"]
    assert first["run_id"] == repeated["run_id"] == read["run_id"]
    expected = "unknown" if state in {"queued", "blocked"} else state
    assert read["execution_state"] == expected, read
    if expected == "unknown":
        assert read["requires_reconciliation"] is True and read["retryable"] is False
    assert entry.invocation.call_count == 1
    run = entry.repository.get(first["run_id"])
    assert run.tool_calls[0].status == "running" and not run.tool_calls[0].finished_at
    assert not run.steps[0].finished_at


@pytest.mark.parametrize("wrapper", ["result", "output", "data"])
@pytest.mark.parametrize("outer_retryable", [None, True])
def test_admin_nested_no_retry_receipt_preserves_original_effect(
    admin_employee, monkeypatch, wrapper, outer_retryable
):
    from collections import OrderedDict

    from app.utils.resilience import rate_limiter

    monkeypatch.setattr(rate_limiter, "_tool_breakers", OrderedDict())
    entry = admin_employee
    entry.state.output = {
        "success": False,
        "error_code": "upstream_unavailable",
        wrapper: {"success": False, "retryable": False, "summary": "original effect retained"},
        **({"retryable": outer_retryable} if outer_retryable is not None else {}),
    }
    with entry.client() as client:
        first = client.post("/employees/clerk/execute", json=entry.body).json()
        replay = client.post("/employees/clerk/execute", json=entry.body).json()
        read = client.get(
            "/employees/clerk/runs", params={"idempotency_key": "stable-request"}
        ).json()
    assert entry.invocation.call_count == 1
    assert first["run_id"] == replay["run_id"] == read["run_id"]
    assert first["attempts"] == replay["attempts"] == read["attempts"] == 1
    assert not first["success"] and not replay["success"] and not read["success"]
    with entry.factory() as db:
        row = db.query(EmployeeRunLog).one()
        assert row.status == "failed" and row.attempts == 1
        assert json.loads(row.output_json) == read["data"]
        assert (
            db.connection().exec_driver_sql("SELECT count(*) FROM admin_employee_effects").scalar()
            == 1
        )


@pytest.mark.parametrize("code", ["timeout", "upstream_unavailable", "rate_limited"])
@pytest.mark.parametrize("retryable", [None, True])
def test_admin_transient_error_after_effect_does_not_replay(
    admin_employee, monkeypatch, code, retryable
):
    from collections import OrderedDict

    from app.utils.resilience import rate_limiter

    monkeypatch.setattr(rate_limiter, "_tool_breakers", OrderedDict())
    entry = admin_employee
    # The real SQL effect is committed before the provider returns an error label.
    # That label cannot establish that the original invocation had no effect.
    entry.state.output = {
        "success": False,
        "error": "provider did not confirm the committed operation",
        "error_code": code,
        **({"retryable": retryable} if retryable is not None else {}),
    }
    with entry.client() as client:
        first = client.post("/employees/clerk/execute", json=entry.body).json()
        replay = client.post("/employees/clerk/execute", json=entry.body).json()
        read = client.get(
            "/employees/clerk/runs", params={"idempotency_key": "stable-request"}
        ).json()
    assert first["run_id"] == replay["run_id"] == read["run_id"]
    with entry.factory() as db:
        effects = db.connection().exec_driver_sql("SELECT count(*) FROM admin_employee_effects")
        assert (effects.scalar(), entry.invocation.call_count, first["attempts"]) == (1, 1, 1)
    assert first["attempts"] == replay["attempts"] == read["attempts"] == 1
    assert not first["success"] and not replay["success"] and not read["success"]
    assert read["retryable"] is False and read["data"]["error_code"] == code
    with entry.factory() as db:
        assert db.query(AgentRunRecord).count() == db.query(AgentTaskRecord).count() == 1
        row = db.query(EmployeeRunLog).one()
        assert row.status == "failed" and row.attempts == 1
        assert json.loads(row.output_json) == read["data"]
        assert (
            db.connection().exec_driver_sql("SELECT count(*) FROM admin_employee_effects").scalar()
            == 1
        )


@pytest.mark.parametrize("error_type", [OSError, RuntimeError, TypeError])
def test_admin_unknown_exception_and_missing_key_read_never_dispatch(admin_employee, error_type):
    entry = admin_employee
    entry.state.error = error_type("receipt unavailable")
    with entry.client() as client:
        missing = client.get("/employees/clerk/runs", params={"idempotency_key": "missing"})
        assert missing.status_code == 404 and entry.invocation.call_count == 0
        first = client.post("/employees/clerk/execute", json=entry.body).json()
        repeated = client.post("/employees/clerk/execute", json=entry.body).json()
    assert first["execution_state"] == repeated["execution_state"] == "unknown"
    assert first["run_id"] == repeated["run_id"]
    assert entry.invocation.call_count == 1
    with entry.factory() as db:
        assert (
            db.connection().exec_driver_sql("SELECT count(*) FROM admin_employee_effects").scalar()
            == 1
        )


def test_admin_programming_error_is_logged_without_replaying_original_effect(
    admin_employee, caplog
):
    entry = admin_employee
    entry.state.error = RuntimeError("synthetic employee contract failure")
    with entry.client() as client:
        first = client.post("/employees/clerk/execute", json=entry.body).json()
        read = client.get(
            "/employees/clerk/runs", params={"idempotency_key": "stable-request"}
        ).json()
        repeated = client.post("/employees/clerk/execute", json=entry.body).json()
    assert any(
        record.exc_info and record.exc_info[1] is entry.state.error for record in caplog.records
    )
    assert first["run_id"] == read["run_id"] == repeated["run_id"]
    assert (
        first["execution_state"]
        == read["execution_state"]
        == repeated["execution_state"]
        == "unknown"
    )
    assert read["retryable"] is repeated["retryable"] is False
    entry.invocation.assert_called_once()
    with entry.factory() as db:
        assert (
            db.connection().exec_driver_sql("SELECT count(*) FROM admin_employee_effects").scalar()
            == 1
        )


@pytest.mark.parametrize("code", ["timeout", "upstream_unavailable", "rate_limited"])
@pytest.mark.parametrize(
    "marker,status",
    [
        ({"retryable": False}, "failed"),
        ({"outcome": "unknown"}, "unknown"),
        ({"reconciliation_required": True}, "unknown"),
    ],
)
def test_admin_employee_explicit_no_retry_preserves_original_effect(
    admin_employee, code, marker, status
):
    entry = admin_employee
    entry.state.output = {
        "success": False,
        "error": "original invocation refused replay",
        "error_code": code,
        **marker,
    }
    with entry.client() as client:
        first = client.post("/employees/clerk/execute", json=entry.body).json()
        repeated = client.post("/employees/clerk/execute", json=entry.body).json()
        read = client.get(
            "/employees/clerk/runs", params={"idempotency_key": "stable-request"}
        ).json()
    assert entry.invocation.call_count == 1
    assert first["run_id"] == repeated["run_id"] == read["run_id"]
    assert first["attempts"] == read["attempts"] == 1
    assert not first["success"] and not repeated["success"] and not read["success"]
    assert read["retryable"] is False
    with entry.factory() as db:
        row = db.query(EmployeeRunLog).one()
        assert row.status == status and row.attempts == 1
        assert json.loads(row.output_json) == read["data"]
        assert (
            db.connection().exec_driver_sql("SELECT count(*) FROM admin_employee_effects").scalar()
            == 1
        )


@pytest.mark.parametrize("code", ["timeout", "upstream_unavailable", "rate_limited"])
def test_admin_employee_not_started_receipt_does_not_create_an_outer_retry(admin_employee, code):
    entry = admin_employee
    dispatch = entry.invocation.side_effect

    def fail_before_dispatch(*args, **kwargs):
        if entry.invocation.call_count < 3:
            return {
                "success": False,
                "error": "temporarily unavailable before dispatch",
                "error_code": code,
                "retryable": True,
                "execution_status": "not_started",
            }
        return dispatch(*args, **kwargs)

    entry.invocation.side_effect = fail_before_dispatch
    with entry.client() as client:
        first = client.post("/employees/clerk/execute", json=entry.body).json()
        repeated = client.post("/employees/clerk/execute", json=entry.body).json()
        read = client.get(
            "/employees/clerk/runs", params={"idempotency_key": "stable-request"}
        ).json()
    assert entry.invocation.call_count == 1
    assert first["run_id"] == repeated["run_id"] == read["run_id"]
    assert first["attempts"] == repeated["attempts"] == read["attempts"] == 1
    assert not first["success"] and first["execution_state"] == "failed"
    assert read["retryable"] is False and read["data"]["error_code"] == code
    with entry.factory() as db:
        row = db.query(EmployeeRunLog).one()
        assert row.status == "failed" and row.attempts == 1 and row.verified == 0
        assert json.loads(row.output_json) == read["data"]
        assert (
            db.connection().exec_driver_sql("SELECT count(*) FROM admin_employee_effects").scalar()
            == 0
        )


def test_admin_read_is_owner_tenant_mod_scoped_and_runtime_input_is_untrusted(
    admin_employee, trusted_actor
):
    entry = admin_employee
    forged = {
        **entry.body,
        "input_data": {
            "value": 1,
            "mod_id": "forged",
            "runtime_context": {"tenant_id": 999},
        },
    }
    with entry.client() as client:
        first = client.post("/employees/clerk/execute", json=forged)
        assert first.status_code == 200, first.text
        assert (
            client.post("/employees/clerk/execute", json=entry.body).json()["run_id"]
            == first.json()["run_id"]
        )
        for actor in (
            trusted_actor(user_id=18, role="admin"),
            trusted_actor(user_id=19, tenant_id=8, role="admin"),
        ):
            response = client.get(
                "/employees/clerk/runs",
                params={"idempotency_key": "stable-request"},
                headers=actor.headers,
            )
            assert response.status_code == 404, response.text
        mod_actor = trusted_actor(user_id=17, role="admin", mod_id="different-mod")
        response = client.post(
            "/employees/clerk/execute", json=entry.body, headers=mod_actor.headers
        )
        assert response.status_code == 409, response.text
        with entry.factory.begin() as db:
            db.query(AgentRunRecord).filter_by(run_id=first.json()["run_id"]).delete()
        for headers in (entry.actor.headers, mod_actor.headers):
            missing = client.get(
                "/employees/clerk/runs",
                params={"idempotency_key": "stable-request"},
                headers=headers,
            )
            assert missing.status_code == 404 and missing.json()["execution_state"] == "unknown"
            assert "run_id" not in missing.json()
    assert entry.invocation.call_count == 1


def test_admin_abandoned_admission_becomes_unknown_only_after_original_budget(
    admin_employee, monkeypatch
):
    from app.application.admin_control.employee_run import EmployeeWork

    entry = admin_employee
    work = EmployeeWork(
        "clerk",
        "work",
        {},
        17,
        7,
        entry.actor.session_id,
        entry.actor.context["workspace_root"],
        "abandoned",
        dict(entry.actor.context),
    )

    class ProcessStopped(BaseException):
        pass

    def stop(_):
        raise ProcessStopped

    with pytest.raises(ProcessStopped):
        employee_run.execute_admitted_employee(work, stop)
    before = employee_run.read_employee_receipt("clerk", "abandoned", entry.actor.context)
    assert before["execution_state"] == "running"
    monkeypatch.setattr(employee_run, "utc_now_iso", lambda: "2999-01-01T00:00:00+00:00")
    after = employee_run.read_employee_receipt("clerk", "abandoned", entry.actor.context)
    assert after["run_id"] == before["run_id"] and after["execution_state"] == "unknown"
    assert after["requires_reconciliation"] is True and after["retryable"] is False
    canonical = entry.repository.get(after["run_id"])
    assert canonical.status == "blocked"
    assert canonical.metadata["recovery"]["state"] == "manual_reconciliation_required"
    assert (
        entry.repository.get_task(user_id="17", tenant_id="7", task_id=after["task_id"]).status
        == "blocked"
    )
    assert entry.invocation.call_count == 0  # Receipt CAS never dispatches employee work.
