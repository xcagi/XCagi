"""Startup reconciliation yields to the first owner of a queued task."""

from app.application.agent_orchestrator import AgentRun
from app.application.agent_orchestrator.task_execution_sql_repository import (
    SQLAlchemyTaskExecutionRepository,
)
from tests.test_application.test_stale_run_reconciler import (
    _backdate_run,
    _iso,
    _make_repo,
    reconciler,
)
from tests.test_application.test_stale_run_reconciler import (
    _offline_recovery as _offline_recovery,
)


def test_startup_yields_if_first_enqueue_wins_after_missing_queue_read(tmp_path, monkeypatch):
    from sqlalchemy.orm import Session

    from app.db.models.agent import AgentTaskExecutionRecord

    engine, factory, repo = _make_repo(tmp_path, "first-enqueue.db")
    queue = SQLAlchemyTaskExecutionRepository(session_factory=factory)
    try:
        run = AgentRun(user_id="owner", message="original task", status="running")
        repo.save(run)
        _backdate_run(factory, run.run_id, status="running", updated_at=_iso(-300))
        before = repo.get(run.run_id)
        original_get = Session.get
        first_read = True
        acquired = None

        def get_then_claim(session, entity, ident, **kwargs):
            nonlocal first_read, acquired
            row = original_get(session, entity, ident, **kwargs)
            if (
                first_read
                and entity is AgentTaskExecutionRecord
                and ident == run.run_id
                and row is None
            ):
                first_read = False
                queue.enqueue(before)
                lease = queue.claim("live-worker", run_id=run.run_id, lease_seconds=300)
                assert lease is not None
                acquired = lease.to_dict()
            return row

        monkeypatch.setattr(Session, "get", get_then_claim)
        assert reconciler.reconcile_stale_running_runs(repository=repo) == 0
        assert repo.get(run.run_id).to_dict() == before.to_dict()
        assert acquired is not None and queue.get(run.run_id).to_dict() == acquired
    finally:
        engine.dispose()
