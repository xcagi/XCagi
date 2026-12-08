"""First-commit approval, concurrent continuation and historical task receipt recovery."""

import pytest

from app.application.agent_orchestrator import AgentRun, SQLAlchemyAgentRunRepository
from tests.fixtures.task_admission import admission_sessions as admission_sessions


def test_initial_approval_is_visible_in_the_first_admission_commit(admission_sessions, monkeypatch):
    from app.application.agent_orchestrator import AgentOrchestrator
    from app.application.workflow.workflow_types import PlanGraph, WorkflowNode

    repository = SQLAlchemyAgentRunRepository(session_factory=admission_sessions)
    reader = SQLAlchemyAgentRunRepository(session_factory=admission_sessions)
    create = repository.create_task_run
    observed = []

    def observe_commit(run, **options):
        saved, created = create(run, **options)
        snapshot = reader.get(saved.run_id)
        observed.append((snapshot.status, snapshot.steps[0].status, len(snapshot.tool_calls)))
        return saved, created

    monkeypatch.setattr(repository, "create_task_run", observe_commit)
    service = AgentOrchestrator(repository=repository)
    options = {
        "user_id": "owner",
        "message": "query",
        "plan": PlanGraph(
            plan_id="initial-approval",
            intent="query",
            nodes=[
                WorkflowNode(
                    node_id="query", tool_id="customers", action="query", params={"keyword": "x"}
                )
            ],
        ),
    }
    first = service.start_task_from_plan(**options)
    replay = service.start_task_from_plan(**options)
    assert observed == [("waiting_user", "waiting_user", 0)]
    assert first.run_id == replay.run_id
    assert sum(event.event_type == "task.approval_required" for event in replay.events) == 1


def test_ignored_continue_preserves_a_concurrent_receipt(admission_sessions, monkeypatch):
    from app.application.agent_orchestrator import AgentOrchestrator

    repository = SQLAlchemyAgentRunRepository(session_factory=admission_sessions)
    writer = SQLAlchemyAgentRunRepository(session_factory=admission_sessions)
    original = repository.save(AgentRun(user_id="owner", message="work", status="running"))
    read = repository.get_for_execution
    committed = []

    def concurrent_update(run_id):
        snapshot = read(run_id)
        winner = writer.get(run_id)
        winner.add_event("worker.observed", "worker receipt")
        winner.metadata["dispatch"] = {"state": "running", "worker_id": "active-worker"}
        committed.append(writer.save(winner).to_dict())
        return snapshot

    monkeypatch.setattr(repository, "get_for_execution", concurrent_update)
    result = AgentOrchestrator(repository=repository).continue_run(
        original.run_id, approved_step_id="already-resolved"
    )
    persisted = writer.get(original.run_id)
    assert persisted.to_dict() == committed[0]
    assert result.to_dict() == persisted.to_dict()


@pytest.mark.parametrize(
    ("concurrent_cancel", "has_fingerprint"), [(False, True), (True, True), (False, False)]
)
def test_unified_task_backfill_preserves_current_sql_run(
    admission_sessions, monkeypatch, concurrent_cancel, has_fingerprint
):
    import json

    from app.application.agent_orchestrator import AgentOrchestrator
    from app.application.agent_orchestrator.unified_task import create_unified_task
    from app.db.models.agent import AgentRunRecord, AgentTaskRecord

    repo = SQLAlchemyAgentRunRepository(session_factory=admission_sessions)
    service = AgentOrchestrator(repository=repo)

    def submit():
        return create_unified_task(
            orchestrator=service,
            user_id="owner",
            task_id="legacy-task",
            title="lookup",
            message="lookup",
            tool_id="customers",
            action="query",
            params={"keyword": "original"},
            runtime_context={"tenant_id": "tenant-a"},
        )

    original = submit().run
    with admission_sessions.begin() as db:
        db.query(AgentTaskRecord).filter_by(active_run_id=original.run_id).delete()
        if not has_fingerprint:
            # This schema generation kept only the original planned tool call.
            row = db.get(AgentRunRecord, original.run_id)
            payload = json.loads(row.payload_json)
            del payload["metadata"]["task_request_fingerprint"]
            row.payload_json = json.dumps(payload)
    original = repo.get(original.run_id)
    assert service.get_task(user_id="owner", task_id="legacy-task", tenant_id="tenant-a") is None
    lookup = service.list_task_runs
    authoritative = original

    def lookup_then_progress(**kwargs):
        nonlocal authoritative
        observed = lookup(**kwargs)
        assert [r.run_id for r in observed] == [original.run_id]
        if concurrent_cancel:
            peer = AgentOrchestrator(
                repository=SQLAlchemyAgentRunRepository(session_factory=admission_sessions)
            )
            authoritative = peer.cancel_run(original.run_id, requested_by="owner")
            assert authoritative.status == "cancelled"
        return observed

    monkeypatch.setattr(service, "list_task_runs", lookup_then_progress)
    result = submit()
    assert result.deduplicated
    assert result.run.to_dict() == authoritative.to_dict()
    assert repo.get(original.run_id).to_dict() == authoritative.to_dict()
    replay = submit()
    assert replay.deduplicated and replay.run.to_dict() == authoritative.to_dict()
    task = service.get_task(user_id="owner", task_id="legacy-task", tenant_id="tenant-a")
    assert (task.active_run_id, task.status, task.updated_at) == (
        authoritative.run_id,
        authoritative.status,
        authoritative.updated_at,
    )
    with admission_sessions() as db:
        assert db.query(AgentRunRecord).count() == db.query(AgentTaskRecord).count() == 1
