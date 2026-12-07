"""Historical decisions, restart and in-flight employee control."""

from __future__ import annotations

import pytest

from app.application.admin_control import employee_run
from app.application.agent_orchestrator import SQLAlchemyAgentRunRepository
from app.application.employee_runtime import run_ledger
from app.db.models.agent import AgentRunRecord
from app.db.models.employee_run_log import EmployeeRunLog
from tests.fixtures.admin_employee import admin_employee as admin_employee
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_integer_employee_history_decision_is_scoped_and_idempotent(admin_employee, decision):
    case = admin_employee
    actor = str(case.actor.user_id)
    entries = []
    for tenant, employee in [(7, "clerk"), (8, "clerk"), (7, "auditor")]:
        log_id = run_ledger.create_employee_run_log(employee_id=employee, tenant_id=tenant)
        run_ledger.request_employee_approval(log_id, tenant_id=tenant, approver=actor)
        entries.append(log_id)
    own, foreign, peer = entries
    with case.client() as client:

        def decide(log_id, choice=decision):
            return client.post(
                f"/employees/clerk/runs/{log_id}/decision", json={"decision": choice}
            )

        for inaccessible in [peer, foreign, max(entries) + 1]:
            assert decide(inaccessible).status_code == 404
        first = decide(own)
        assert first.status_code == 200, first.text
        assert first.json()["decision_scope"] == "historical_employee_log"
        assert first.json()["execution_approved"] is False
        after_first = run_ledger.employee_lifecycle(own, tenant_id=7)
        assert decide(own).json() == first.json()
        assert decide(own, "reject" if decision == "approve" else "approve").status_code == 409
    assert run_ledger.employee_lifecycle(own, tenant_id=7) == after_first
    with case.factory() as db:
        assert (
            db.get(EmployeeRunLog, peer).status
            == db.get(EmployeeRunLog, foreign).status
            == "awaiting_approval"
        )
        assert db.query(AgentRunRecord).count() == 0
    case.invocation.assert_not_called()


@pytest.mark.parametrize("old_receipt", [False, True])
def test_employee_integer_decision_returns_original_authority_without_modifying_it(
    admin_employee, old_receipt
):
    from app.domain.task_lifecycle.control import SessionBook

    case = admin_employee
    case.state.output = {"success": False, "pending_approval": True}
    with case.client() as client:
        executed = client.post("/employees/clerk/execute", json=case.body)
        assert executed.status_code == 200, executed.text
        result = executed.json()
        log_id = result["employee_run_id"]
        agent_id = result["agent_run_id"]
        key = result["idempotency_key"]
        with case.factory.begin() as db:
            book = SessionBook(db)
            scope = ("employee", str(case.actor.tenant_id), str(log_id))
            body = book.get(*scope)
            assert body["agent_admission"]["run_id"] == agent_id
            if old_receipt:
                del body["agent_admission"]
                book.put(*scope, body)
        before = case.repository.get(agent_id).to_dict()
        admission_hint = {"idempotency_key": key} if old_receipt else {}
        path = f"/employees/clerk/runs/{log_id}/decision"
        forged = client.post(path, json={"decision": "approve", "idempotency_key": key + "-wrong"})
        assert forged.status_code == 409
        assert "agent_run_id" not in forged.json()
        for decision in ["approve", "reject"]:
            response = client.post(path, json={"decision": decision, **admission_hint})
            assert response.status_code == 409, response.text
            payload = response.json()
            assert payload["decision_scope"] == "agent_run"
            assert payload["agent_run_id"] == agent_id and payload["task_id"] == result["task_id"]
            assert payload["run_url"] == f"/api/agent/runs/{agent_id}"
            assert payload["approval_workspace_url"] == "/api/approval/requests"
    with case.factory() as db:
        assert db.get(EmployeeRunLog, log_id).status == "awaiting_approval"
    assert case.repository.get(agent_id).to_dict() == before
    case.invocation.assert_called_once()


def test_historical_employee_decision_honors_expiry_before_history_is_read(admin_employee):
    from datetime import UTC, datetime, timedelta

    from app.domain.task_lifecycle.control import SessionBook

    case = admin_employee
    log_id = run_ledger.create_employee_run_log(employee_id="clerk", tenant_id=7)
    run_ledger.request_employee_approval(log_id, tenant_id=7, approver=str(case.actor.user_id))
    scope = ("employee", "7", str(log_id))
    with case.factory.begin() as db:
        book = SessionBook(db)
        body = book.get(*scope)
        body["approval_requested_at"] = (datetime.now(UTC) - timedelta(days=2)).isoformat()
        book.put(*scope, body)
    with case.client() as client:
        path = f"/employees/clerk/runs/{log_id}/decision"
        assert client.post(path, json={"decision": "approve"}).status_code == 409
        assert client.post(path, json={"decision": "reject"}).status_code == 409
    with case.factory() as db:
        assert db.get(EmployeeRunLog, log_id).status == "rejected"
        history = SessionBook(db).get(*scope)["history"]
        assert [event["code"] for event in history].count("approval_timeout") == 1
    case.invocation.assert_not_called()


@pytest.mark.parametrize("control", ["pause", "cancel"])
@pytest.mark.parametrize("phase", ["published", "after_effect", "settling", "settling_intent"])
def test_admin_control_fences_original_delivery(admin_employee, monkeypatch, control, phase):
    from app.application.agent_orchestrator import AgentOrchestrator
    from app.application.agent_orchestrator.task_execution_sql_repository import (
        SQLAlchemyTaskExecutionRepository,
    )

    entry = admin_employee
    queue = SQLAlchemyTaskExecutionRepository(session_factory=entry.factory)
    service = AgentOrchestrator(repository=entry.repository)
    applied = []

    def stop(run_id):
        assert queue.claim("independent-worker", lease_seconds=60, run_id=run_id) is None
        if phase == "settling_intent":
            entry.repository.request_task_control(run_id, control, requested_by="17")
        else:
            stopped = getattr(service, control + "_run")(run_id, requested_by="17")
            assert stopped.status == {"pause": "paused", "cancel": "cancelled"}[control]
        applied.append(run_id)

    if phase == "published":
        publish = employee_run.publish_task_run

        def stop_before_claim(**kwargs):
            publication = publish(**kwargs)
            if not publication.deduplicated:
                stop(publication.run.run_id)
            return publication

        monkeypatch.setattr(employee_run, "publish_task_run", stop_before_claim)
    elif phase == "after_effect":
        execute = entry.invocation.side_effect

        def stop_after_effect(*args, **kwargs):
            result = execute(*args, **kwargs)
            stop(kwargs["runtime_context"]["run_id"])
            return result

        entry.invocation.side_effect = stop_after_effect
    else:
        save = SQLAlchemyAgentRunRepository.save_if_unchanged

        def stop_before_receipt(repo, run, previous, **kwargs):
            if kwargs.get("require_uncontrolled") and run.final_output.get(
                "admin_employee_receipt"
            ):
                stop(run.run_id)
            return save(repo, run, previous, **kwargs)

        monkeypatch.setattr(SQLAlchemyAgentRunRepository, "save_if_unchanged", stop_before_receipt)

    with entry.client() as client:
        first = client.post("/employees/clerk/execute", json=entry.body)
        if phase == "settling_intent":
            in_flight = entry.repository.get(first.json()["run_id"])
            assert in_flight.status == "running" and in_flight.tool_calls[0].output
            assert service._apply_requested_control(in_flight)
        retry = client.post("/employees/clerk/execute", json=entry.body)
        read = client.get(
            "/employees/clerk/runs", params={"idempotency_key": entry.body["idempotency_key"]}
        )
    assert first.status_code == retry.status_code == read.status_code == 200
    run_id = first.json()["run_id"]
    assert applied == [run_id] and read.json() == retry.json()
    assert retry.json()["deduplicated"] and retry.json()["run_id"] == run_id
    run = entry.repository.get(run_id)
    assert run.status == {"pause": "paused", "cancel": "cancelled"}[control]
    assert entry.repository.latest_task_control(run_id).status == "applied"
    assert len(run.steps) == len(run.tool_calls) == 1
    assert queue.get(run_id) is None
    effects = int(phase != "published")
    assert entry.invocation.call_count == run.steps[0].attempt_count == effects
    with entry.factory() as db:
        assert (
            db.connection().exec_driver_sql("SELECT count(*) FROM admin_employee_effects").scalar()
            == effects
        )
    if effects:
        assert first.json()["execution_state"] == retry.json()["execution_state"] == "unknown"
        assert retry.json()["requires_reconciliation"] and not retry.json()["retryable"]
        assert run.tool_calls[0].output["employee_run_id"] > 0
    else:
        assert first.json()["execution_state"] == retry.json()["execution_state"] == run.status
        assert not run.tool_calls[0].output


@pytest.mark.parametrize("control", ["pause", "cancel"])
def test_published_control_intent_blocks_employee_before_state_projection(
    admin_employee, monkeypatch, control
):
    entry = admin_employee
    publish = employee_run.publish_task_run

    def request_only(**kwargs):
        publication = publish(**kwargs)
        if not publication.deduplicated:
            entry.repository.request_task_control(
                publication.run.run_id, control, requested_by="17"
            )
        return publication

    monkeypatch.setattr(employee_run, "publish_task_run", request_only)
    with entry.client() as client:
        first = client.post("/employees/clerk/execute", json=entry.body)
        retry = client.post("/employees/clerk/execute", json=entry.body)
    assert first.status_code == retry.status_code == 200
    assert first.json()["run_id"] == retry.json()["run_id"]
    run = entry.repository.get(first.json()["run_id"])
    assert run.steps[0].attempt_count == 0
    assert entry.repository.latest_task_control(run.run_id).status == "requested"
    entry.invocation.assert_not_called()


def test_startup_respects_sync_employee_deadline_without_worker_readmission(
    admin_employee, monkeypatch
):
    from datetime import datetime, timedelta

    from app.application.agent_orchestrator.stale_run_reconciler import reconcile_stale_running_runs
    from app.application.agent_orchestrator.task_execution_sql_repository import (
        SQLAlchemyTaskExecutionRepository,
    )

    entry = admin_employee
    queue = SQLAlchemyTaskExecutionRepository(session_factory=entry.factory)
    publish = employee_run.publish_task_run

    def inspect_original(**kwargs):
        publication = publish(**kwargs)
        if not publication.deduplicated:
            run = publication.run
            deadline = datetime.fromisoformat(run.metadata["admin_employee_receipt_deadline"])
            fresh = deadline - timedelta(seconds=1)
            assert fresh > datetime.fromisoformat(run.updated_at) + timedelta(seconds=60)
            assert reconcile_stale_running_runs(now=fresh.isoformat()) == 0
            assert entry.repository.get(run.run_id).status == "running"
            assert queue.claim("other-process", lease_seconds=60, run_id=run.run_id) is None
            assert (
                reconcile_stale_running_runs(now=(deadline + timedelta(seconds=1)).isoformat()) == 1
            )
            assert entry.repository.get(run.run_id).status == "unknown"
            assert queue.get(run.run_id) is None
        return publication

    monkeypatch.setattr(employee_run, "publish_task_run", inspect_original)
    with entry.client() as client:
        first = client.post("/employees/clerk/execute", json=entry.body)
        retry = client.post("/employees/clerk/execute", json=entry.body)
    assert first.status_code == retry.status_code == 200
    assert first.json()["run_id"] == retry.json()["run_id"]
    assert retry.json()["execution_state"] == "unknown" and not retry.json()["retryable"]
    entry.invocation.assert_not_called()


@pytest.mark.parametrize("control", ["cancel", "pause"])
def test_control_keeps_historical_unconfirmed_employee_effect(admin_employee, monkeypatch, control):
    import copy

    from app.application.agent_orchestrator import AgentOrchestrator

    entry = admin_employee
    service = AgentOrchestrator(repository=entry.repository)
    publish = employee_run.publish_task_run

    def stop_historical(**kwargs):
        publication = publish(**kwargs)
        if not publication.deduplicated:
            # Historical versions registered the step as running, with no
            # attempt/time distinguishing admission from a submitted effect.
            old = copy.deepcopy(publication.run)
            assert old.steps[0].status == "pending"
            old.steps[0].status = "running"
            entry.repository.save(old)
            stopped = getattr(service, control + "_run")(old.run_id, requested_by="17")
            assert stopped.metadata["recovery"]["state"] == "manual_reconciliation_required"
        return publication

    monkeypatch.setattr(employee_run, "publish_task_run", stop_historical)
    with entry.client() as client:
        first = client.post("/employees/clerk/execute", json=entry.body)
        replay = client.post("/employees/clerk/execute", json=entry.body)
    assert first.status_code == replay.status_code == 200
    assert first.json()["run_id"] == replay.json()["run_id"]
    assert first.json()["execution_state"] == replay.json()["execution_state"] == "unknown"
    assert replay.json()["requires_reconciliation"] and not replay.json()["retryable"]
    entry.invocation.assert_not_called()
