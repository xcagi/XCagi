"""Admin readback of original child execution evidence."""

from __future__ import annotations

import json

import pytest

from app.application.agent_orchestrator import SQLAlchemyAgentRunRepository
from app.application.agent_orchestrator.run_state_dimensions import run_state_dimensions
from app.db.models.agent import AgentRunRecord
from tests.fixtures.admin_employee import admin_employee as admin_employee
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


@pytest.mark.parametrize(
    "outcome",
    [
        "completed",
        "failed",
        "missing",
        "foreign_parent",
        "foreign_mod",
        "foreign_task",
        "foreign_employee",
        "missing_parent_call",
        "manual",
        "interrupted",
        "extra_effect",
        "other_child",
        "cas_lost",
        "unverified",
        "changed_business",
        "unknown_io",
        "waiting_completed",
        "waiting_rollback",
        "waiting_control",
        "waiting_lease",
        "waiting_effects",
        "waiting_child_lease",
        "waiting_child_unknown",
        "waiting_child_effects",
        "waiting_child_active",
    ],
)
def test_admin_reads_current_exact_child_receipt_without_reexecution(
    admin_employee, outcome, monkeypatch, tmp_path, local_tools
):
    from app.application.agent_orchestrator import AgentOrchestrator, AgentRun
    from app.application.agent_orchestrator.task_context import apply_task_context
    from app.application.workflow.workflow_types import PlanGraph, WorkflowNode
    from app.db.models.purchase_unit import PurchaseUnit
    from app.infrastructure.tenant_scope import tenant_scope

    entry = admin_employee
    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "enterprise")
    monkeypatch.setenv("XCAGI_TOOL_IDEMPOTENCY_PATH", str(tmp_path / "child-claims.sqlite"))
    monkeypatch.setattr("app.db.SessionLocal", entry.factory)
    monkeypatch.setattr("app.application.customer_app_service.get_customers_session", entry.factory)
    monkeypatch.setattr(
        "app.mod_sdk.erp_customers_facade.is_erp_customers_via_service_enabled",
        lambda: False,
    )
    service = AgentOrchestrator(repository=entry.repository)

    def delegate(employee_id, task, payload, **kwargs):
        context = dict(kwargs["runtime_context"])
        context.update(
            parent_run_id=context["run_id"],
            parent_task_id=context["task_id"],
            task_id="child-task",
        )
        # This is a business child, not a conversational checkpoint. Its signed
        # actor and original parent/task links retain authentication and lineage.
        for key in ("run_id", "agent_run_id", "conversation_id", "session_id"):
            context.pop(key, None)
        child = service.start_run_from_plan(
            user_id="17",
            message="delegated original",
            plan=PlanGraph(
                plan_id="original-customer-child",
                intent="customers_create",
                nodes=[
                    WorkflowNode(
                        node_id="create",
                        tool_id="customers",
                        action="create",
                        params={"unit_name": "original delegated customer"},
                        risk="high",
                        idempotent=False,
                    )
                ],
            ),
            runtime_context=context,
            auto_execute=False,
        )
        assert child.status == entry.repository.get(child.run_id).status == "queued"
        assert child.tool_calls == []
        if outcome == "missing_parent_call":
            with entry.factory.begin() as db:
                row = db.get(AgentRunRecord, context["parent_run_id"])
                damaged = json.loads(row.payload_json)
                damaged["tool_calls"] = []
                row.payload_json = json.dumps(damaged)
        return {
            "success": True,
            "summary": "accepted",
            "execution_state": "queued",
            "agent_run_id": child.run_id,
            **({"reconciliation_required": True} if outcome == "unknown_io" else {}),
        }

    entry.invocation.side_effect = delegate
    with entry.client() as client:
        first = client.post("/employees/clerk/execute", json=entry.body).json()
        assert first.get("child_run_id"), first
        child = entry.repository.get(first["child_run_id"])
        assert first["success"] is False
        if outcome not in {"missing_parent_call", "unknown_io"}:
            assert first["execution_state"] == "running"
            assert first["child_receipt"]["execution_state"] == "queued"
            assert entry.repository.get(first["run_id"]).status == "running"
        if outcome == "completed":
            from app.application.agent_orchestrator.stale_run_reconciler import (
                reconcile_stale_running_runs,
            )

            # A healthy queued child may survive its synchronous parent's original
            # callback budget. Only the child's verified result settles this parent.
            assert reconcile_stale_running_runs(now="2999-01-01T00:00:00+00:00") == 0
            assert entry.repository.get(first["run_id"]).status == "running"
        if outcome == "missing":
            with entry.factory.begin() as db:
                db.query(AgentRunRecord).filter_by(run_id=child.run_id).delete()
        else:
            if outcome in {"failed", "unverified"}:
                if outcome == "unverified":
                    previous = entry.repository.get(child.run_id)
                    child.status = "running"
                    assert entry.repository.save_if_unchanged(child, previous)
                child.status = "failed" if outcome == "failed" else "completed"
                child.final_output = {
                    "success": outcome != "failed",
                    "response": "original child envelope without independent proof",
                }
            else:
                context = child.metadata["runtime_context"]
                service._execute_with_durable_lease(child, runtime_context=context)
                assert child.status == "waiting_user", child.to_dict()
                if outcome.startswith("waiting_"):
                    waiting = client.get(
                        "/employees/clerk/runs", params={"idempotency_key": "stable-request"}
                    ).json()
                    assert waiting["execution_state"] == "waiting_approval", waiting
                    waiting_parent = entry.repository.get(first["run_id"])
                    assert waiting_parent.status == "waiting_user"
                    waiting_task = entry.repository.get_task(
                        user_id="17", tenant_id="7", task_id=first["task_id"]
                    ).to_dict()
                    if outcome == "waiting_control":
                        command = entry.repository.request_task_control(
                            first["run_id"], "pause", requested_by="17"
                        )
                    elif outcome == "waiting_lease":
                        from app.application.agent_orchestrator.task_execution_sql_repository import (
                            SQLAlchemyTaskExecutionRepository,
                        )

                        queue = SQLAlchemyTaskExecutionRepository(session_factory=entry.factory)
                        queue.enqueue(waiting_parent)
                        assert queue.claim(
                            "parent-worker", run_id=waiting_parent.run_id, lease_seconds=60
                        )
                        parent_lease = queue.get(waiting_parent.run_id).to_dict()
                    elif outcome == "waiting_effects":
                        from app.domain.task_lifecycle.control import SessionBook

                        with entry.factory.begin() as db:
                            SessionBook(db).put(
                                "agent", "7", waiting_parent.run_id, {"effects": ["parent-effect"]}
                            )
                child = service.continue_run(
                    child.run_id,
                    approved_by="17",
                    approved_step_id="create",
                    runtime_context=context,
                )
                if outcome == "waiting_control":
                    # 父任务暂停会随冻结合同向子任务传播，子任务不得继续执行新效果。
                    assert child.status == "blocked", child.to_dict()
                else:
                    assert child.status == "completed", child.to_dict()
                    assert child.tool_calls[-1].metadata["verification"]["accepted"] is True
                    with tenant_scope(7), entry.factory() as db:
                        rows = db.query(PurchaseUnit).filter_by(tenant_id=7).all()
                        assert [(row.unit_name, row.tenant_id) for row in rows] == [
                            ("original delegated customer", 7)
                        ]
                    if outcome == "changed_business":
                        with tenant_scope(7), entry.factory.begin() as db:
                            db.query(PurchaseUnit).filter_by(tenant_id=7).delete()
            if outcome == "foreign_parent":
                child.metadata["runtime_context"]["parent_run_id"] = "unrelated"
            if outcome == "foreign_mod":
                child.metadata["runtime_context"]["mod_id"] = "unrelated"
            if outcome == "foreign_task":
                child.metadata["runtime_context"]["parent_task_id"] = "unrelated"
            if outcome == "foreign_employee":
                child.metadata["runtime_context"]["employee_id"] = "unrelated"
            if outcome in {
                "unverified",
                "foreign_parent",
                "foreign_mod",
                "foreign_task",
                "foreign_employee",
            }:
                # Simulate damaged durable data. The real repository correctly
                # rejects forged frozen identities or completion without proof.
                with entry.factory.begin() as db:
                    row = db.get(AgentRunRecord, child.run_id)
                    row.status = child.status
                    row.payload_json = json.dumps(child.to_dict())
                assert entry.repository.get(child.run_id).status == "completed"
            else:
                entry.repository.save(child)
        if outcome in {"manual", "interrupted", "extra_effect", "other_child"}:
            parent = entry.repository.get(first["run_id"])
            if outcome == "manual":
                parent.metadata["recovery"] = {"state": "manual_reconciliation_required"}
            elif outcome == "interrupted":
                parent.metadata["stream_interruption"] = {"outcome": "unknown"}
            elif outcome == "extra_effect":
                from app.application.agent_orchestrator.run_models import ToolCall

                parent.tool_calls.append(ToolCall("extra", "extra", "write", "apply"))
            else:
                from app.application.agent_orchestrator.run_audit_scope import (
                    attach_child_result,
                )

                other = AgentRun(user_id="17", message="another child", status="running")
                other.metadata["runtime_context"] = {
                    **parent.metadata["runtime_context"],
                    "parent_run_id": parent.run_id,
                    "task_id": "other-child-task",
                }
                apply_task_context(other, other.metadata["runtime_context"])
                entry.repository.save(other)
                assert attach_child_result(parent, other)
            entry.repository.save(parent)
        if outcome in {"waiting_child_lease", "waiting_child_unknown"}:
            from app.application.agent_orchestrator.task_execution_sql_repository import (
                SQLAlchemyTaskExecutionRepository,
            )

            child_queue = SQLAlchemyTaskExecutionRepository(session_factory=entry.factory)
            child_queue.enqueue(child)
            claim = child_queue.claim("child-worker", run_id=child.run_id, lease_seconds=60)
            assert claim is not None
            if outcome == "waiting_child_unknown":
                assert child_queue.mark_open_effect(
                    child.run_id,
                    "undecided-child-effect",
                    owner_id="child-worker",
                    execution_count=claim.execution_count,
                )
                child_queue.finish(
                    child.run_id, "child-worker", "failed", execution_count=claim.execution_count
                )
                assert child_queue.get(child.run_id).state == "unknown"
            child_execution = child_queue.get(child.run_id).to_dict()
            child_history = child_queue.lifecycle(child.run_id)
        elif outcome == "waiting_child_effects":
            from app.domain.task_lifecycle.control import SessionBook

            with entry.factory.begin() as db:
                SessionBook(db).put("agent", "7", child.run_id, {"effects": ["child-effect"]})
        elif outcome == "waiting_child_active":
            child.metadata["execution"]["state"] = "active"
            entry.repository.save(child)
        if outcome.startswith("waiting_"):
            child_before = entry.repository.get(child.run_id).to_dict()
        if outcome == "cas_lost":

            def competing_write(repository, proposed, previous):
                current = entry.repository.get(previous.run_id)
                current.add_event("audit.note", "concurrent writer retained the current parent")
                entry.repository.save(current)
                return False

            monkeypatch.setattr(SQLAlchemyAgentRunRepository, "save_if_unchanged", competing_write)
        elif outcome == "waiting_rollback":
            original_save = SQLAlchemyAgentRunRepository.save_in_session
            projection_states = []

            def fail_final_projection(repository, db, run, **kwargs):
                if run.run_id == first["run_id"] and run.status == "completed":
                    raise OSError("interrupt final parent receipt persistence")
                original_save(repository, db, run, **kwargs)
                if run.run_id == first["run_id"]:
                    projection_states.append(run.status)

            monkeypatch.setattr(
                SQLAlchemyAgentRunRepository, "save_in_session", fail_final_projection
            )
        read = client.get(
            "/employees/clerk/runs", params={"idempotency_key": "stable-request"}
        ).json()
        replay = client.post("/employees/clerk/execute", json=entry.body).json()
    expected = (
        "completed"
        if outcome == "waiting_completed"
        else "blocked"
        if outcome == "waiting_control"
        else "waiting_approval"
        if outcome.startswith("waiting_")
        else outcome
        if outcome in {"completed", "failed"}
        else "running"
        if outcome == "cas_lost"
        else "unknown"
    )
    assert read["execution_state"] == replay["execution_state"] == expected, read
    assert read["run_id"] == first["run_id"]
    assert read["child_run_id"] == child.run_id
    assert read["success"] is (expected == "completed")
    assert entry.invocation.call_count == 1
    parent = entry.repository.get(first["run_id"])
    task = entry.repository.get_task(user_id="17", tenant_id="7", task_id=first["task_id"])
    parent_state = (
        "waiting_user"
        if expected == "waiting_approval"
        else "blocked"
        if expected == "unknown"
        else expected
    )
    assert parent.status == task.status == parent_state
    assert read["state_dimensions"] == replay["state_dimensions"] == run_state_dimensions(parent)
    if expected == "waiting_approval":
        assert parent.to_dict() == waiting_parent.to_dict()
        assert task.to_dict() == waiting_task
    if outcome.startswith("waiting_") and outcome != "waiting_control":
        assert entry.repository.get(child.run_id).to_dict() == child_before
    if outcome == "waiting_completed":
        original_events = {event.event_id for event in waiting_parent.events}
        published = [event for event in parent.events if event.event_id not in original_events]
        assert len(published) == 4
        assert sum(event.event_type == "employee.receipt_reconciled" for event in published) == 1
        transitions = sorted(
            (event for event in published if event.event_type == "run.state_changed"),
            key=lambda event: event.data["sequence"],
        )
        assert [(event.data["from_status"], event.data["to_status"]) for event in transitions] == [
            ("waiting_user", "queued"),
            ("queued", "running"),
            ("running", "completed"),
        ]
    elif outcome == "waiting_rollback":
        assert projection_states == ["queued", "running", "queued", "running"]
    elif outcome == "waiting_control":
        pending = entry.repository.latest_task_control(parent.run_id)
        assert pending.command_id == command.command_id and pending.status == "requested"
    elif outcome == "waiting_lease":
        assert queue.get(parent.run_id).to_dict() == parent_lease
    elif outcome == "waiting_effects":
        with entry.factory() as db:
            assert SessionBook(db).get("agent", "7", parent.run_id)["effects"] == ["parent-effect"]
    elif outcome in {"waiting_child_lease", "waiting_child_unknown"}:
        assert child_queue.get(child.run_id).to_dict() == child_execution
        assert child_queue.lifecycle(child.run_id) == child_history
    elif outcome == "waiting_child_effects":
        with entry.factory() as db:
            assert SessionBook(db).get("agent", "7", child.run_id)["effects"] == ["child-effect"]
    if expected == "unknown":
        assert parent.metadata["recovery"]["state"] == "manual_reconciliation_required"
    else:
        assert parent.final_output["admin_employee_receipt"]["execution_state"] == expected


@pytest.mark.parametrize("child_state", ["missing", "running", "unknown"])
def test_admin_first_claimed_success_requires_original_child_evidence(admin_employee, child_state):
    from app.application.agent_orchestrator import AgentRun
    from app.application.agent_orchestrator.task_context import apply_task_context

    entry = admin_employee

    def delegate(employee_id, task, payload, **kwargs):
        context = dict(kwargs["runtime_context"])
        child = AgentRun(
            user_id="17",
            message="original child",
            status="running" if child_state == "running" else "completed",
        )
        context.update(
            parent_run_id=context["run_id"],
            parent_task_id=context["task_id"],
            task_id="initial-child-task",
            employee_id=employee_id,
        )
        child.metadata["runtime_context"] = context
        apply_task_context(child, context)
        if child_state == "unknown":
            child.final_output = {"success": False, "requires_reconciliation": True}
        if child_state != "missing":
            entry.repository.save(child)
        return {
            "success": True,
            "execution_state": "completed",
            "agent_run_id": child.run_id,
            "summary": "claimed child completion",
        }

    entry.invocation.side_effect = delegate
    with entry.client() as client:
        response = client.post("/employees/clerk/execute", json=entry.body).json()
    expected = "running" if child_state == "running" else "unknown"
    assert response["execution_state"] == expected and response["success"] is False
    parent = entry.repository.get(response["run_id"])
    task = entry.repository.get_task(user_id="17", tenant_id="7", task_id=response["task_id"])
    assert parent.status == task.status == ("running" if expected == "running" else "blocked")
    assert entry.invocation.call_count == 1
