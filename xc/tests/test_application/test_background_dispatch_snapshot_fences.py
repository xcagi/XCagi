"""Regression coverage for stale approval, dispatch and finalization snapshots."""

from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

from app.application.agent_orchestrator import task_background
from app.application.agent_orchestrator.run_models import AgentRun
from app.application.agent_runtime import verification_budget


class SnapshotRepository:
    """Inject an interleaving at the existing compare-and-save boundary."""

    def __init__(self, run):
        self.current = copy.deepcopy(run)
        self.before_compare = None
        self.blind_writes = 0

    def get(self, run_id):
        assert run_id == self.current.run_id
        return copy.deepcopy(self.current)

    def save(self, run):
        self.blind_writes += 1
        self.current = copy.deepcopy(run)
        return self.get(run.run_id)

    def save_if_unchanged(self, run, previous, *, require_uncontrolled=False):
        if self.before_compare is not None:
            hook, self.before_compare = self.before_compare, None
            hook()
        if self.current.to_dict() != previous.to_dict():
            return False
        self.current = copy.deepcopy(run)
        return True


@pytest.fixture
def background(monkeypatch):
    monkeypatch.setattr(task_background, "requires_retry_reconciliation", lambda run: False)
    monkeypatch.setattr(verification_budget, "prepare_child_time", lambda repository, run: None)
    runner = task_background.BackgroundTaskExecutionMixin()
    runner._apply_requested_control = lambda run: False
    return runner


def test_dispatch_does_not_execute_after_concurrent_cancel(background):
    run = AgentRun(user_id="owner", message="dispatch", status="queued")
    repo = background._repo = SnapshotRepository(run)

    def cancel():
        repo.current.status = "cancelled"

    repo.before_compare = cancel
    background._execute_with_durable_lease = lambda *args, **kwargs: pytest.fail(
        "a losing dispatch must not start execution"
    )
    result = background.execute_dispatched_run(run.run_id)
    assert result.status == "cancelled"
    assert repo.current.status == "cancelled"
    assert not repo.blind_writes


@pytest.mark.parametrize("owner", ["dispatch", "direct"])
@pytest.mark.parametrize("status", ["running", "retrying"])
def test_dispatch_observes_existing_execution_owner(background, owner, status):
    run = AgentRun(user_id="owner", message="dispatch", status=status)
    if owner == "dispatch":
        # Dispatch ownership is published before the execution lease is acquired.
        run.metadata["dispatch"] = {"state": "running", "started_at": "original"}
    else:
        # A synchronous plan can own execution even with legacy dispatch metadata.
        run.metadata["dispatch"] = "legacy"
        run.metadata["execution"] = {"state": "active", "started_at": "original"}
    repo = background._repo = SnapshotRepository(run)
    background._execute_with_durable_lease = lambda *args, **kwargs: pytest.fail(
        "a second dispatch entered the original execution"
    )
    assert background.execute_dispatched_run(run.run_id).to_dict() == run.to_dict()
    assert repo.current.to_dict() == run.to_dict()


def test_overlapping_dispatch_reads_first_sql_claim_before_execution(tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.application.agent_orchestrator import AgentOrchestrator
    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository

    engine = create_engine(f"sqlite:///{tmp_path / 'dispatch-race.sqlite'}")
    sessions = sessionmaker(bind=engine)
    owner = AgentOrchestrator(repository=SQLAlchemyAgentRunRepository(session_factory=sessions))
    caller = AgentOrchestrator(repository=SQLAlchemyAgentRunRepository(session_factory=sessions))
    run = owner._repo.save(AgentRun(user_id="owner", message="race", status="queued"))
    calls = []

    def execute(staged, **kwargs):
        calls.append(staged.run_id)
        duplicate = caller.execute_dispatched_run(staged.run_id)
        assert duplicate.metadata["dispatch"] == staged.metadata["dispatch"]
        assert len(duplicate.events) == len(staged.events)
        staged.status = "failed"
        staged.error = "tool_unavailable"
        owner._repo.save(staged)

    monkeypatch.setattr(owner, "_execute_with_durable_lease", execute)
    monkeypatch.setattr(
        caller, "_execute_with_durable_lease", lambda staged, **kwargs: calls.append(staged.run_id)
    )
    try:
        receipt = owner.execute_dispatched_run(run.run_id)
        assert calls == [run.run_id]
        assert receipt.status == "failed" and receipt.error == "tool_unavailable"
        assert receipt.to_dict() == caller.get_run(run.run_id).to_dict()
    finally:
        engine.dispose()


@pytest.mark.parametrize("new_owner", [False, True])
def test_dispatch_finalization_uses_only_current_owner_receipt(background, new_owner):
    run = AgentRun(user_id="owner", message="dispatch", status="queued")
    repo = background._repo = SnapshotRepository(run)

    def execute(staged, **kwargs):
        # The durable executor commits the authoritative receipt. The local
        # dispatch object can be older than this stored observation.
        repo.current.metadata["concurrent_receipt"] = {"kept": True}
        if new_owner:
            repo.current.metadata["dispatch"]["started_at"] = "new-attempt"
            repo.current.metadata["execution"] = {"state": "active"}
        else:
            repo.current.status = "completed"
            repo.current.metadata["execution"] = {"state": "idle"}

    background._execute_with_durable_lease = execute
    result = background.execute_dispatched_run(run.run_id)
    assert result.metadata["concurrent_receipt"] == {"kept": True}
    assert not repo.blind_writes
    if new_owner:
        assert result.metadata["dispatch"]["started_at"] == "new-attempt"
        assert "finished_at" not in result.metadata["dispatch"]
    else:
        assert result.status == "completed"
        assert result.metadata["dispatch"]["state"] == "completed"
        assert result.metadata["dispatch"]["finished_at"]


def test_dispatch_finalization_cannot_overwrite_newer_control(background):
    run = AgentRun(user_id="owner", message="dispatch", status="queued")
    repo = background._repo = SnapshotRepository(run)

    def execute(staged, **kwargs):
        repo.current.metadata["execution"] = {"state": "idle"}

        def cancel():
            repo.current.status = "cancelled"
            repo.current.metadata["dispatch"] = {"state": "cancelled"}

        repo.before_compare = cancel

    background._execute_with_durable_lease = execute
    result = background.execute_dispatched_run(run.run_id)
    assert result.status == "cancelled"
    assert result.metadata["dispatch"] == {"state": "cancelled"}
    assert not repo.blind_writes


def test_approval_without_waiting_step_is_read_only(background):
    run = AgentRun(user_id="owner", message="approval", status="queued")
    repo = background._repo = SnapshotRepository(run)
    background._find_waiting_step = lambda *args, **kwargs: None
    assert background.stage_approved_run(
        run.run_id, approved_by="owner", approved_step_id="old"
    ).status == "queued"
    assert not repo.blind_writes


def test_approval_does_not_overwrite_concurrent_control(background, monkeypatch):
    from app.application.agent_orchestrator import session_renewal

    run = AgentRun(user_id="owner", message="approval", status="waiting_user")
    repo = background._repo = SnapshotRepository(run)
    background._find_waiting_step = lambda *args, **kwargs: SimpleNamespace(step_id="step")
    monkeypatch.setattr(session_renewal, "renew_approval_session", lambda *args, **kwargs: None)

    def apply(candidate, step, **kwargs):
        candidate.status = "queued"

    monkeypatch.setattr(task_background, "apply_approved_step", apply)

    def cancel():
        repo.current.status = "cancelled"

    repo.before_compare = cancel
    assert background.stage_approved_run(
        run.run_id, approved_by="owner", approved_step_id="step"
    ) is None
    assert repo.current.status == "cancelled"
    assert not repo.blind_writes
