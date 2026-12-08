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


@pytest.fixture
def diagnostic_command(status_client):
    from modstore_server.diagnostic_terminal import execute_diagnostic_command

    with models.get_session_factory()() as db:
        models.Base.metadata.create_all(db.get_bind())

        def run(command):
            def snapshot():
                response = status_client.get(
                    "/api/scheduler/runtime", params={"stale_after_seconds": 3600}
                )
                response.raise_for_status()
                return response.json()

            return execute_diagnostic_command(db, command, runtime_provider=snapshot)

        yield run


@pytest.mark.parametrize(
    ("original_status", "original_state"), [("failed", "failing"), ("success", "stale")]
)
def test_diagnostic_terminal_reads_recovered_receipt_from_http(
    status_client, diagnostic_command, original_status, original_state
):
    now = datetime.now(UTC)
    dotted_job = f"employee_cron:{ASSIGNMENT}"
    record_employee_cron_registration(ASSIGNMENT, status="success")
    record_job_run(job_id=dotted_job, status=original_status, started_at=now - timedelta(days=3))
    record_job_run(job_id=HANDOFF_JOB, status="success", started_at=now)

    doctor = diagnostic_command("doctor")
    assert doctor["metrics"]["scheduler_failing"] == doctor["metrics"]["scheduler_stale"] == 0
    assert doctor["status"] == "healthy"
    assert diagnostic_command("problems")["items"] == []
    history = diagnostic_command(f"scheduler {dotted_job}")["items"]
    assert [(row["title"], row["severity"], row["data"]["state"]) for row in history] == [
        (dotted_job, "info", original_state)
    ]
    response = status_client.get("/api/scheduler/runtime", params={"stale_after_seconds": 3600})
    jobs = {row["job_id"]: row for row in response.json()["jobs"]}
    assert jobs[dotted_job]["diagnostic_scope"] == "historical"
    assert jobs[HANDOFF_JOB]["diagnostic_scope"] == "current"

    # A newer failure from the original spelling must take precedence again.
    record_job_run(job_id=dotted_job, status="failed", started_at=now - timedelta(seconds=5))
    doctor = diagnostic_command("doctor")
    assert doctor["status"] == "degraded"
    assert doctor["metrics"]["scheduler_failing"] == 1
    assert [row["title"] for row in doctor["items"] if row["severity"] == "error"] == [dotted_job]


def test_policy_held_receipt_stays_readable_alongside_a_real_scheduler_failure(
    status_client, diagnostic_command
):
    record_employee_cron_registration(ASSIGNMENT, status="deferred")
    now = datetime.now(UTC)
    record_job_run(job_id=HANDOFF_JOB, status="failed", started_at=now)
    record_job_run(job_id="nightly_backup", status="failed", started_at=now)

    doctor = diagnostic_command("doctor")
    assert doctor["status"] == "degraded"
    assert doctor["metrics"]["scheduler_failing"] == 1
    errors = [row["title"] for row in doctor["items"] if row["severity"] == "error"]
    assert errors == ["nightly_backup"]
    held = diagnostic_command(f"scheduler {HANDOFF_JOB}")["items"]
    assert [(row["severity"], row["data"]["state"]) for row in held] == [("info", "failing")]
    body = status_client.get("/api/scheduler/runtime").json()
    jobs = {row["job_id"]: row for row in body["jobs"]}
    assert jobs[HANDOFF_JOB]["diagnostic_scope"] == "policy_held"
    assert jobs["nightly_backup"]["diagnostic_scope"] == "current"


@pytest.mark.parametrize("failure", ["never_run", "ledger_unavailable"])
def test_diagnostics_keep_scheduler_degradation_without_a_failed_job(
    status_client, diagnostic_command, monkeypatch, failure
):
    if failure == "never_run":
        record_employee_cron_registration(ASSIGNMENT, status="success")
    else:

        def unavailable(_session):
            raise OSError("isolated scheduler ledger unavailable")

        monkeypatch.setattr("modstore_server.scheduler_runtime._ensure_job_health", unavailable)

    body = status_client.get("/api/scheduler/runtime").json()
    assert body["status"] == "degraded"
    if failure == "never_run":
        assert body["summary"]["actionable_never_run"] == 1
    else:
        assert body["summary"]["error"] == "runtime_status_unavailable"
        listing = diagnostic_command("scheduler")
        assert listing["status"] == "degraded"
        assert listing["metrics"] == {"error": "runtime_status_unavailable"}
    for command in ("doctor", "problems"):
        result = diagnostic_command(command)
        assert result["status"] == "degraded"
        assert result["metrics"]["scheduler_status"] == "degraded"
        if failure == "ledger_unavailable":
            assert result["metrics"]["scheduler_failing"] is None
            assert result["metrics"]["scheduler_stale"] is None
        assert any(row["severity"] == "error" for row in result["items"])
