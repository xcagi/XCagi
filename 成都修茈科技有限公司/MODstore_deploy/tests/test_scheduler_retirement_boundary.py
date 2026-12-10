"""Only observed removal plus a migrated assignment can retire historical failures."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import sessionmaker

from modstore_server import employee_cron_registration_ledger as ledger
from modstore_server import scheduler_runtime as runtime
from modstore_server.api import scheduler_runtime_api as api
from modstore_server.db.db_base import Base
from modstore_server.db.scheduler_ops import JobHealth, JobRun, SchedulerHealthCheckpoint

OLD = "ecosystem-delivery-reporter"
OWNER = "ecosystem-partner-onboard-officer"
CURRENT = OWNER + "." + OLD


@pytest.fixture
def database(tmp_path, monkeypatch):
    from modstore_server import models

    engine = create_engine(f"sqlite:///{tmp_path / 'retirement.sqlite'}")
    Base.metadata.create_all(
        engine, tables=[JobRun.__table__, JobHealth.__table__, SchedulerHealthCheckpoint.__table__]
    )
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(models, "get_session_factory", lambda: factory)
    yield factory
    engine.dispose()


def contracts():
    return {OWNER: {"skills": {OLD: {"employee_id": OWNER, "management_skill_id": OLD}}}}


@pytest.mark.parametrize("active", [{OLD}, {OLD + ".skill"}, {OLD + ":skill"}])
def test_live_old_assignment_never_proves_retirement(active):
    assert ledger.confirmed_retired_migrations({CURRENT}, active, contracts()) == set()


@pytest.mark.parametrize(
    "fault", ["missing_owner", "missing_skill", "wrong_owner", "unrepresented"]
)
def test_missing_migration_evidence_never_proves_retirement(fault):
    work = contracts()
    represented = {CURRENT}
    if fault == "missing_owner":
        work = {}
    elif fault == "missing_skill":
        work[OWNER]["skills"] = {}
    elif fault == "wrong_owner":
        work[OWNER]["skills"][OLD]["employee_id"] = "unrelated"
    else:
        represented = set()
    assert ledger.confirmed_retired_migrations(represented, set(), work) == set()


def test_confirmed_retirement_keeps_original_failure_and_current_owner(database):
    now = datetime.now(UTC)
    runtime.record_job_run(
        job_id="employee_cron:" + OLD,
        status="failed",
        started_at=now - timedelta(days=2),
        error="original_failed",
    )
    ledger.record_employee_cron_registration(OLD, status="success")
    ledger.record_employee_cron_registration(CURRENT, status="success")
    confirmed = ledger.confirmed_retired_migrations({CURRENT}, {CURRENT}, contracts())
    assert confirmed == {OLD}
    ledger.reconcile_employee_cron_registrations({CURRENT}, confirmed_retired_ids=confirmed)
    status = api.scheduler_runtime()
    rows = {r["job_id"]: r for r in status["jobs"]}
    assert rows[ledger.REGISTRATION_PREFIX + OLD]["state"] == "retired"
    assert rows["employee_cron:" + OLD]["diagnostic_scope"] == "retired"
    assert status["summary"]["actionable_failing"] == 0
    assert status["employee_duty"]["retired_registration_count"] == 1
    assert status["employee_duty"]["unregistered_observed_count"] == 0
    assert CURRENT in status["employee_duty_details"]["registered_employee_ids"]
    with database() as session:
        history = session.scalars(select(JobRun).order_by(JobRun.id)).all()
        assert len(history) == 4
        assert history[0].status == "failed" and history[0].error == "original_failed"
        assert history[-1].status == "retired"
    # A fresh runtime reader uses the original SQL projection, never a local hide list.
    assert runtime.get_runtime_status()["summary"]["retired"] == 1
    with database() as session:
        session.execute(delete(JobHealth))
        session.execute(delete(SchedulerHealthCheckpoint))
        session.commit()
    rebuilt = api.scheduler_runtime()
    assert rebuilt["employee_duty"]["retired_registration_count"] == 1
    assert rebuilt["summary"]["actionable_failing"] == 0
    with database() as session:
        assert len(session.scalars(select(JobRun)).all()) == 4


def test_roster_only_and_unknown_missing_registration_remain_failures(database):
    for employee in (OLD, "unknown-duty"):
        ledger.record_employee_cron_registration(employee, status="success")
    ledger.reconcile_employee_cron_registrations(set())
    body = api.scheduler_runtime()
    assert body["employee_duty"]["retired_registration_count"] == 0
    assert body["employee_duty"]["registration_failing_count"] == 2
    assert body["summary"]["actionable_failing"] == 2


@pytest.mark.parametrize("late", ["success", "failed"])
def test_execution_after_retirement_is_current_conflict_not_hidden(database, late):
    ledger.record_employee_cron_registration(OLD, status="retired")
    runtime.record_job_run(job_id="employee_cron:" + OLD, status=late, started_at=datetime.now(UTC))
    body = api.scheduler_runtime()
    assert body["employee_duty"]["retired_registration_count"] == 0
    assert body["employee_duty"]["retirement_conflict_count"] == 1
    assert body["summary"]["actionable_failing"] >= 1
    registration = next(r for r in body["jobs"] if r["job_id"] == ledger.REGISTRATION_PREFIX + OLD)
    assert registration["observed_state"] == "retired" and registration["state"] == "failing"
    execution = next(r for r in body["jobs"] if r["job_id"] == "employee_cron:" + OLD)
    assert execution["diagnostic_scope"] == "current" and execution["last_status"] == late


@pytest.mark.parametrize("status", ["success", "deferred"])
def test_active_retired_registration_stays_actionable(database, status):
    ledger.record_employee_cron_registration(OLD, status=status)
    body = api.scheduler_runtime()
    assert body["employee_duty"]["retirement_conflict_count"] == 1
    assert body["summary"]["actionable_failing"] == 1


def test_invalid_retirement_for_current_role_cannot_hide_missing_work(database):
    ledger.record_employee_cron_registration(OWNER, status="retired")
    body = api.scheduler_runtime()
    assert body["employee_duty"]["retirement_conflict_count"] == 1
    assert body["summary"]["actionable_failing"] == 1
    runtime.record_job_run(job_id="ordinary-job", status="retired", started_at=datetime.now(UTC))
    assert (
        next(x for x in runtime.get_runtime_status()["jobs"] if x["job_id"] == "ordinary-job")[
            "state"
        ]
        == "failing"
    )
