"""A confirmed monthly slot has one durable run, including after reconnecting."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Barrier
from zoneinfo import ZoneInfo

import pytest

from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
from app.application.agent_orchestrator.task_execution_sql_repository import (
    SQLAlchemyTaskExecutionRepository,
)
from app.application.employee_runtime import scheduler
from app.application.employee_runtime import scheduler_canonical as cron
from app.db.models.agent import AgentRunRecord, AgentTaskExecutionRecord, AgentTaskRecord
from tests.application.test_employee_runtime_scheduler import _reset_scheduler as _reset_scheduler
from tests.application.test_employee_runtime_scheduler import canonical_cron as canonical_cron
from tests.fixtures.backend_ci_isolation import trusted_actors_on_engine
from tests.fixtures.task_admission import admission_sessions as admission_sessions


@pytest.fixture
def trusted_actor(monkeypatch, admission_sessions):
    with admission_sessions() as db:
        engine = db.get_bind()
    yield from trusted_actors_on_engine(engine, monkeypatch)


@pytest.mark.parametrize("days", [(1, 15), (29, 30, 31)])
def test_concurrent_monthly_admission_and_reconnect(canonical_cron, days):
    case = canonical_cron
    job = scheduler._jobs["daily-orchestrator"]
    job.schedule, job.weekdays, job.monthdays = "monthly", (), days
    tomorrow = datetime.now(ZoneInfo(job.timezone)) + timedelta(days=1)
    job.next_run_at = scheduler._initial_scheduled_run(tomorrow, job.hour, job.minute, (), days)
    assert job.next_run_at.day in days
    context = case.actor.context
    assert scheduler.set_employee_cron_registration(
        job.job_id, enabled=True, runtime_context=context, monthly_rule=job.monthly_rule
    )["success"]
    generation = cron.registered_contexts(job, case.repository)[0]["_cron_registration_generation"]
    barrier = Barrier(3)

    def submit(repo, queue):
        return cron.submit_occurrence(
            job,
            task=job.task,
            payload={},
            context=dict(context),
            scheduled_for=job.next_run_at,
            repository=repo,
            queue=queue,
            automatic=True,
            registration_generation=generation,
        )

    def contender():
        barrier.wait(timeout=10)
        return submit(case.repository, case.queue)

    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(contender) for _ in range(3)]
        receipts = [future.result(timeout=30) for future in futures]
    run_id = receipts[0]["run_id"]
    assert run_id and {r["run_id"] for r in receipts} == {run_id}
    assert {r["execution_state"] for r in receipts} == {"waiting_approval"}

    # Drop the connection pool and construct fresh repositories on the same SQL ledger.
    factory = case.actor.factory
    with factory() as db:
        engine = db.get_bind()
    engine.dispose()
    repo = SQLAlchemyAgentRunRepository(session_factory=factory)
    queue = SQLAlchemyTaskExecutionRepository(session_factory=factory)
    assert cron.registered_contexts(job, repo)[0]["_cron_registration_generation"] == generation
    replay = submit(repo, queue)
    assert replay["run_id"] == run_id
    assert replay["execution_state"] == "waiting_approval"
    assert queue.claim("no-approval", lease_seconds=60) is None
    with factory() as db:
        assert db.query(AgentTaskRecord).one().active_run_id == run_id
        assert db.query(AgentRunRecord).one().run_id == run_id
        assert db.query(AgentTaskExecutionRecord).one().run_id == run_id
