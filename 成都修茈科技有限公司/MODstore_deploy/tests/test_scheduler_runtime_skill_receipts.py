"""The public scheduler projection joins original registration and duty receipts."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from modstore_server import models
from modstore_server.api.scheduler_runtime_api import router
from modstore_server.db.scheduler_ops import JobHealth, JobRun, SchedulerHealthCheckpoint
from modstore_server.employee_cron_registration_ledger import record_employee_cron_registration
from modstore_server.employee_duty_cron_runtime import execute_employee_cron_duty
from modstore_server.scheduler_runtime import record_job_run

ASSIGNMENT = "doc-knowledge-curator.retention-officer"
HANDOFF_JOB = "employee_cron:doc-knowledge-curator:retention-officer"


@pytest.fixture
def status_client(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'scheduler.db'}")
    for table in (JobRun, JobHealth, SchedulerHealthCheckpoint):
        table.__table__.create(engine)
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(models, "get_session_factory", lambda: sessions)
    monkeypatch.setattr(
        "modstore_server.storage_pressure_self_heal.get_storage_pressure_status",
        lambda **kwargs: {"ok": True},
    )
    app = FastAPI()
    app.include_router(router)
    try:
        with TestClient(app) as client:
            yield client
    finally:
        engine.dispose()


def test_registered_skill_handoff_is_observed_and_deferred(status_client):
    record_employee_cron_registration(ASSIGNMENT, status="success")
    handoff = execute_employee_cron_duty(
        employee_id="doc-knowledge-curator",
        work_contract={
            "management_skill_id": "retention-officer",
            "trigger": {"cron": "* * * * *"},
            "timezone": "Asia/Shanghai",
            "risk_level": "medium",
        },
        task_brief="read retention status",
        schedule_source="duty_work_contract",
        project_root="",
    )
    assert handoff["status"] == "awaiting_host"

    body = status_client.get("/api/scheduler/runtime").json()
    assert body["employee_duty_details"]["observed_employee_ids"] == [ASSIGNMENT]
    assert body["employee_duty_details"]["deferred_employee_ids"] == [ASSIGNMENT]
    assert body["employee_duty_details"]["successful_employee_ids"] == []
    assert body["employee_duty"]["last_success_count"] == 0
    assert body["employee_duty"]["deferred_count"] == 1
    assert body["employee_duty"]["unregistered_observed_count"] == 0
    assert body["summary"]["actionable_never_run"] == 0
    assert {(job["job_id"], job["last_status"]) for job in body["jobs"]} == {
        (f"employee_cron_registered:{ASSIGNMENT}", "success"),
        (HANDOFF_JOB, "deferred"),
    }


def test_latest_receipt_across_spellings_preserves_history_and_real_failures(status_client):
    record_employee_cron_registration(ASSIGNMENT, status="success")
    record_employee_cron_registration("another-owner.retention-officer", status="success")
    now = datetime.now(UTC)
    dotted_job = f"employee_cron:{ASSIGNMENT}"
    record_job_run(job_id=dotted_job, status="failed", started_at=now)
    # The later committed receipt started earlier. Ledger order decides recovery.
    record_job_run(job_id=HANDOFF_JOB, status="success", started_at=now - timedelta(seconds=2))
    record_job_run(job_id="employee_cron:retired-owner", status="failed", started_at=now)
    body = status_client.get("/api/scheduler/runtime").json()
    details = body["employee_duty_details"]
    assert details["successful_employee_ids"] == [ASSIGNMENT]
    assert details["never_run_employee_ids"] == ["another-owner.retention-officer"]
    assert details["unregistered_observed_employee_ids"] == ["retired-owner"]
    assert body["summary"]["failing"] == 2
    assert body["summary"]["actionable_failing"] == 1

    record_job_run(job_id=dotted_job, status="failed", started_at=now - timedelta(seconds=5))
    body = status_client.get("/api/scheduler/runtime").json()
    assert body["employee_duty_details"]["failing_employee_ids"] == [ASSIGNMENT]
    assert body["employee_duty_details"]["successful_employee_ids"] == []
    assert body["summary"]["actionable_failing"] == 2

    record_employee_cron_registration(ASSIGNMENT, status="deferred")
    body = status_client.get("/api/scheduler/runtime").json()
    assert body["summary"]["policy_held_failures"] == 1
    assert body["summary"]["actionable_failing"] == 1
    assert body["employee_duty_details"]["approval_required_employee_ids"] == [ASSIGNMENT]
