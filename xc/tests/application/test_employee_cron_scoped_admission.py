"""Durable original-account admission observations, including real inbox delivery."""
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.exc import OperationalError

from app.application.employee_runtime import scheduler, scheduler_execution
from app.application.employee_runtime import scheduler_canonical as cron
from app.application.employee_runtime.scheduler_scoped_admission import (
    observe_scoped,
    scoped_status,
)
from app.db.models import NeuroEventLog
from app.db.models.agent import AgentRunRecord, AgentTaskExecutionRecord
from app.db.models.mobile_notification import MobileNotificationOutbox
from app.fastapi_routes.mobile_extensions.routes_devices import DeviceRoutes, DeviceRoutesPorts
from app.infrastructure.auth.dependencies import resolve_session_user
from app.utils.time import utc_now_naive
from tests.application.test_employee_runtime_scheduler import _reset_scheduler
from tests.application.test_employee_runtime_scheduler import canonical_cron as canonical_cron
from tests.fixtures.backend_ci_isolation import trusted_actor
from tests.fixtures.task_admission import admission_sessions as admission_sessions


def enrolled(case, monkeypatch):
    job = scheduler._jobs["daily-orchestrator"]
    assert scheduler.set_employee_cron_registration(
        job.job_id, enabled=True, runtime_context=case.actor.context,
    )["success"]
    job.next_run_at += timedelta(days=1)

    class Clock(datetime):
        instant = job.next_run_at

        @classmethod
        def now(cls, tz=None):
            return cls.instant.astimezone(tz)
    monkeypatch.setattr(scheduler_execution, "datetime", Clock)
    return job, Clock


def test_scoped_failure_restart_delivery_and_original_recovery(canonical_cron, monkeypatch):
    case = canonical_cron
    actor = case.actor
    job, clock = enrolled(case, monkeypatch)
    due = clock.instant
    other = case.create_actor(tenant_id=99)
    same_tenant = case.create_actor(tenant_id=actor.tenant_id)
    execute = scheduler._execute_job_task
    monkeypatch.setattr(scheduler, "_execute_job_task", lambda *a, **k: (False, {}, "unknown"))
    for _ in range(2):
        tick = scheduler.run_employee_cron_job(job.job_id, source="cron")
        assert not tick["admitted"] and not tick["scoped_audit_unavailable"]
    note = scheduler.get_employee_cron_jobs(runtime_context=actor.context)[0]["admission_observation"]
    assert note["status"] == "pending" and note["reason"] == "admission_unconfirmed"
    assert note["scheduled_for"] == due.astimezone(UTC).isoformat()
    with actor.factory() as db:
        outbox = db.query(MobileNotificationOutbox).one()
        assert outbox.user_id == actor.user_id and not outbox.delivered and outbox.data_json == "{}"
        assert db.query(AgentRunRecord).count() == 0
    # A new interpreter opens the host database, verifies the saved enrollment and
    # sees the original incident. It cannot send a second notice during cooldown.
    child_env = os.environ.copy()
    with actor.factory() as db:
        if db.bind.dialect.name == "postgresql":
            from sqlalchemy import text
            schema = db.scalar(text("SELECT current_schema()"))
            child_env["PGOPTIONS"] = "-c search_path=" + schema
    subprocess.run([sys.executable, "-c", """
import os, sys
from datetime import datetime
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app import db
from app.db import session
from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
from app.application.employee_runtime import scheduler, scheduler_canonical as cron
from app.application.employee_runtime.scheduler_scoped_admission import scoped_status, observe_scoped
from app.application.facades import session_facade
from app.domain.shared_services.session_service import SessionService
factory = sessionmaker(bind=create_engine(os.environ["DATABASE_URL"]))
db.HostSessionLocal = session.SessionLocal = factory
session_facade.get_session_service = SessionService
repo = SQLAlchemyAgentRunRepository(session_factory=factory)
job = scheduler._jobs.get("daily-orchestrator")
if job is None:
    scheduler.refresh_employee_scheduler_jobs()
    job = scheduler._jobs["daily-orchestrator"]
job.employee_id = sys.argv[3]  # The parent fixture installs the tenant receipt-clerk job.
job.next_run_at = datetime.fromisoformat(sys.argv[1])
ctx, = cron.registered_contexts(job, repo)
generation = ctx.pop("_cron_registration_generation")
prior = scoped_status(job, ctx, repo)
assert prior["status"] == "pending" and prior["notification_id"] == int(sys.argv[2])
assert observe_scoped(job, ctx, generation, repo, job.next_run_at, failure="admission_unconfirmed") == "pending"
""", due.isoformat(), str(note["notification_id"]), job.employee_id], env=child_env, check=True, timeout=40)
    app = FastAPI()
    ports = DeviceRoutesPorts(database=actor.factory.begin, warning=lambda *_: None,
                              ensure_mobile_device_table=lambda: None, now=utc_now_naive,
                              ensure_outbox_table=lambda: None)
    app.include_router(DeviceRoutes(ports, resolve_session_user).router)
    with TestClient(app) as client:
        url = "/notifications/pending/ack-required"
        ack = f"/notifications/{note['notification_id']}/delivered"
        for denied in (other, same_tenant):
            assert client.get(url, headers=denied.headers).json()["data"]["notifications"] == []
            assert client.post(ack, headers=denied.headers).status_code == 404
            assert scoped_status(job, denied.context, case.repository) is None
        for _ in range(2):
            items = client.get(url, headers=actor.headers).json()["data"]["notifications"]
            assert [item["id"] for item in items] == [note["notification_id"]]
        assert client.post(ack, headers=actor.headers).json()["data"]["delivered"] is True
        assert client.get(url, headers=actor.headers).json()["data"]["notifications"] == []
    # Rebuild process-local state on a later day; the original SQL slot is still due.
    monkeypatch.setattr(scheduler, "_jobs", {})
    scheduler.refresh_employee_scheduler_jobs()
    clock.instant = due + timedelta(days=1)
    monkeypatch.setattr(scheduler, "_execute_job_task", execute)
    scheduler.run_employee_cron_job(job.job_id, source="cron")
    after = scheduler.get_employee_cron_jobs(runtime_context=actor.context)[0]["admission_observation"]
    assert after["status"] == "admitted" and after["scheduled_for"] == note["scheduled_for"]
    assert after["first_seen_at"] == note["first_seen_at"]
    assert [item["status"] for item in after["history"]] == ["admitted", "pending", "pending", "pending"]
    with actor.factory() as db:
        run = db.query(AgentRunRecord).one()
        assert db.query(AgentTaskExecutionRecord).one().run_id == run.run_id
        assert run.status != "completed"
        assert db.query(NeuroEventLog).filter_by(event_type="cron.admission.admitted").count() == 1
        assert db.query(MobileNotificationOutbox).one().delivered


def test_scoped_atomic_rollback_concurrency_and_revoked_registration(canonical_cron, monkeypatch):
    case = canonical_cron
    actor = case.actor
    job, clock = enrolled(case, monkeypatch)
    generation = cron.registered_contexts(job, case.repository)[0]["_cron_registration_generation"]

    def fail():
        return observe_scoped(job, actor.context, generation, case.repository, clock.instant,
                              failure="admission_unconfirmed")

    def reject(mapper, connection, target):
        raise OperationalError("audit write unavailable", None, Exception("test failure"))

    event.listen(NeuroEventLog, "before_insert", reject)
    try:
        assert fail() == "unknown"
    finally:
        event.remove(NeuroEventLog, "before_insert", reject)
    with actor.factory() as db:
        assert db.query(MobileNotificationOutbox).count() == 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(lambda _: fail(), range(4))) == ["pending"] * 4
    with actor.factory() as db:
        assert db.query(MobileNotificationOutbox).count() == 1
        assert db.query(NeuroEventLog).filter_by(event_type="cron.admission.pending").count() == 4
    for enabled in (False, True):
        assert scheduler.set_employee_cron_registration(
            job.job_id, enabled=enabled, runtime_context=actor.context,
        )["success"]
        assert scoped_status(job, actor.context, case.repository) is None
        assert fail() == "unknown"
    with actor.factory() as db:
        assert db.query(MobileNotificationOutbox).count() == 1


def test_read_only_host_reports_unknown_then_recovers(canonical_cron, monkeypatch):
    from sqlalchemy.orm import Session as DatabaseSession
    from sqlalchemy.orm import sessionmaker

    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
    from app.application.employee_runtime import scheduler_scoped_admission

    case = canonical_cron
    job, clock = enrolled(case, monkeypatch)
    slot = clock.instant
    ctx = case.actor.context
    generation = cron.registered_contexts(job, case.repository)[0]["_cron_registration_generation"]

    class ReadOnly(DatabaseSession):
        pass

    @event.listens_for(ReadOnly, "after_begin")
    def read_only(session, transaction, connection):
        statement = ("SET TRANSACTION READ ONLY" if connection.dialect.name == "postgresql"
                     else "PRAGMA query_only=ON")
        connection.exec_driver_sql(statement)

    with case.actor.factory() as db:
        limited = SQLAlchemyAgentRunRepository(session_factory=sessionmaker(bind=db.bind, class_=ReadOnly))
    args = (job, ctx, generation)
    assert observe_scoped(*args, limited, slot, failure="admission_unconfirmed") == "unknown"
    assert scoped_status(job, ctx, case.repository) is None
    monkeypatch.setattr(scheduler_scoped_admission, "datetime", clock)
    created = slot.astimezone(UTC)
    for delay in (0, 299, 300):
        clock.instant = created + timedelta(seconds=delay)
        assert observe_scoped(*args, case.repository, slot, failure="admission_unconfirmed") == "pending"
        with case.actor.factory() as db:
            assert db.query(MobileNotificationOutbox).count() == (2 if delay == 300 else 1)


def test_registration_window_blocks_late_admission_and_preserves_generation(canonical_cron, monkeypatch):
    from app.application.agent_orchestrator.unified_task import UnifiedTaskConflictError

    case = canonical_cron
    job, clock = enrolled(case, monkeypatch)
    monkeypatch.setattr(cron, "datetime", clock)
    slot = job.next_run_at
    clock.instant = slot - timedelta(hours=1)
    bounds = {"effective_start": slot.isoformat(), "effective_end": (slot + timedelta(hours=2)).isoformat()}

    def update(window=None, enabled=True):
        return scheduler.set_employee_cron_registration(job.job_id, enabled=enabled,
            runtime_context=case.actor.context, window=window)

    assert update(bounds)["success"]
    assert cron.registered_contexts(job, case.repository) == []
    assert cron.registration_details(job, case.actor.context, case.repository)["registration_status"] == "upcoming"
    clock.instant = slot
    context, = cron.registered_contexts(job, case.repository)
    generation = context.pop("_cron_registration_generation")
    assert update()["success"]
    assert cron.registered_contexts(job, case.repository)[0]["_cron_registration_generation"] == generation
    clock.instant = slot + timedelta(hours=2)
    assert cron.registration_details(job, context, case.repository)["registration_status"] == "expired"
    assert cron.registered_contexts(job, case.repository) == []
    with case.repository.transaction() as db:
        row = cron._registration_record(db, job, context)
        with pytest.raises(UnifiedTaskConflictError):
            cron._assert_registration_matches(row, context, slot, generation, job=job, new_admission=True)
        assert db.query(AgentTaskExecutionRecord).count() == 0
    for bad in ({"effective_end": "invalid"}, {"effective_start": "2027-01-01T01:00:00"},
                {"effective_end": bounds["effective_start"]}):
        assert update(bad)["error_code"] == "invalid_cron_window"
    assert update(enabled=False)["success"]
    assert update()["success"]
    assert cron.registration_details(job, context, case.repository)["registration_status"] == "expired"
    assert update({"effective_end": None})["success"]
    with case.repository.transaction() as db:
        row = cron._registration_record(db, job, context)
        assert cron._registration_generation(cron._registration_payload(row)) != generation
        with pytest.raises(UnifiedTaskConflictError):
            cron._assert_registration_matches(row, context, slot, generation, job=job, new_admission=True)


def test_expired_registration_keeps_one_original_queued_occurrence(canonical_cron, monkeypatch):
    case = canonical_cron
    job, clock = enrolled(case, monkeypatch)
    monkeypatch.setattr(cron, "datetime", clock)
    slot = job.next_run_at
    ctx = case.actor.context
    clock.instant = slot - timedelta(minutes=1)
    assert scheduler.set_employee_cron_registration(job.job_id, enabled=True, runtime_context=ctx,
        window={"effective_start": slot.isoformat(), "effective_end": (slot + timedelta(hours=1)).isoformat()}
    )["success"]
    assert cron.registered_contexts(job, case.repository) == []
    with case.actor.factory() as db:
        assert db.query(AgentRunRecord).count() == 0
    clock.instant = slot
    scheduler.run_employee_cron_job(job.job_id, source="cron")
    with case.actor.factory() as db:
        run_id = db.query(AgentRunRecord).one().run_id
        assert db.query(AgentTaskExecutionRecord).one().run_id == run_id
    clock.instant = slot + timedelta(days=1)
    scheduler.run_employee_cron_job(job.job_id, source="cron")
    with case.actor.factory() as db:
        assert db.query(AgentRunRecord).one().run_id == run_id
        assert db.query(AgentTaskExecutionRecord).one().run_id == run_id

def test_window_admission_uses_persisted_locked_registration(
    canonical_cron, admission_sessions, monkeypatch
):

    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
    from app.application.agent_orchestrator.unified_task import UnifiedTaskConflictError
    from app.db.models import UserPreference

    case = canonical_cron
    job, clock = enrolled(case, monkeypatch)
    monkeypatch.setattr(cron, "datetime", clock)
    with admission_sessions() as db:
        UserPreference.__table__.create(db.get_bind(), checkfirst=True)
    repo = SQLAlchemyAgentRunRepository(session_factory=admission_sessions)
    slot = job.next_run_at
    end = slot + timedelta(minutes=30)
    context = case.actor.context
    cron.set_registration(job, context, enabled=True, repository=repo, window={
        "effective_start": slot.isoformat(), "effective_end": end.isoformat(),
    })
    recovered, = cron.registered_contexts(job, repo)
    generation = recovered.pop("_cron_registration_generation")
    with repo.transaction() as db:
        row = cron._registration_record(db, job, recovered, lock=True)
        cron._assert_registration_matches(row, recovered, slot, generation, job=job, new_admission=True)
    clock.instant = end
    assert cron.registered_contexts(job, repo) == []
    with repo.transaction() as db:
        row = cron._registration_record(db, job, recovered, lock=True)
        with pytest.raises(UnifiedTaskConflictError):
            cron._assert_registration_matches(row, recovered, slot, generation, job=job, new_admission=True)
        assert db.query(AgentRunRecord).count() == 0

def test_cron_discovery_skips_unrelated_run_models(canonical_cron, monkeypatch):
    from copy import copy

    from app.application.agent_orchestrator import run_record_mapping

    case = canonical_cron
    job = scheduler._jobs["daily-orchestrator"]
    other = copy(job)
    other.job_id = "unrelated-cron"
    ids = []
    for configured in (job, other):
        receipt = cron.submit_occurrence(
            configured, task=configured.task, payload={}, context=case.actor.context,
            scheduled_for=configured.next_run_at, repository=case.repository, queue=case.queue,
        )
        ids.append(receipt["run_id"])

    loaded = []
    decode = run_record_mapping.agent_run_from_dict

    def observed(data):
        loaded.append(data["run_id"])
        return decode(data)

    monkeypatch.setattr(run_record_mapping, "agent_run_from_dict", observed)
    recovered, = cron.registered_contexts(job, case.repository)
    assert str(recovered["user_id"]) == str(case.actor.user_id)
    assert loaded == ids[:1]

    # A disabled explicit enrollment still suppresses the old run.
    cron.set_registration(job, case.actor.context, enabled=False, repository=case.repository)
    loaded.clear()
    assert cron.registered_contexts(job, case.repository) == []
    assert loaded == ids[:1]


def test_run_metadata_prefilter_preserves_legacy_and_identity():
    import json
    from types import SimpleNamespace

    from app.application.agent_orchestrator.run_record_mapping import _record_to_run

    expected = ("cron_occurrence", {"job_id": "daily", "employee_id": "employee"})
    occurrence = {"job_id": "daily", "employee_id": "employee"}

    def record(metadata, run_id="saved"):
        return SimpleNamespace(
            run_id="saved",
            payload_json=json.dumps({"run_id": run_id, "metadata": metadata}),
        )

    assert _record_to_run(
        record([["cron_occurrence", occurrence]]), metadata_match=expected,
    ).metadata["cron_occurrence"] == occurrence
    assert _record_to_run(
        record({"cron_occurrence": {**occurrence, "employee_id": "other"}}),
        metadata_match=expected,
    ) is None
    assert _record_to_run(
        record({"cron_occurrence": occurrence}, run_id="wrong"), metadata_match=expected,
    ) is None
    assert _record_to_run(
        record({"cron_occurrence": occurrence}), metadata_match=expected,
    ).metadata["cron_occurrence"] == occurrence


def test_due_batch_uses_current_registration_and_active_run(canonical_cron, monkeypatch):
    from copy import copy

    from app.application.agent_orchestrator import run_record_mapping
    from app.db.models.agent import AgentTaskRecord

    case = canonical_cron
    job = scheduler._jobs["daily-orchestrator"]
    second = copy(job)
    second.job_id = "second-cron"
    unrelated = copy(job)
    unrelated.job_id = "unrelated-cron"
    receipts = []
    for configured in (job, second, unrelated):
        receipts.append(cron.submit_occurrence(
            configured, task=configured.task, payload={}, context=case.actor.context,
            scheduled_for=configured.next_run_at, repository=case.repository, queue=case.queue,
        )["run_id"])

    candidates = cron.discover_due_candidates([job.job_id, second.job_id], case.repository)
    expected = cron.registered_contexts(job, case.repository)
    built = []
    decode = run_record_mapping.agent_run_from_dict

    def observe(data):
        built.append(data["run_id"])
        return decode(data)

    monkeypatch.setattr(run_record_mapping, "agent_run_from_dict", observe)
    assert cron.registered_contexts(job, case.repository, candidates[job.job_id]) == expected
    assert built == receipts[:1]
    # A newly written opt-out must also suppress a legacy run in the batch.
    cron.set_registration(job, case.actor.context, enabled=False, repository=case.repository)
    assert cron.registered_contexts(job, case.repository, candidates[job.job_id]) == []
    # Removal/replacement of the active attempt is authoritative at use, not discovery.
    with case.repository.transaction() as db:
        db.query(AgentTaskRecord).filter_by(active_run_id=receipts[1]).update({"active_run_id": None})
    assert cron.registered_contexts(second, case.repository, candidates[second.job_id]) == []
    assert receipts[2] not in built


def test_scheduler_loop_discovers_once_and_routes_only_its_own_candidates(canonical_cron, monkeypatch):
    from threading import Event

    stop = Event()
    calls = []
    discovered = []
    real_discover = cron.discover_due_candidates

    def discover(ids, repository):
        discovered.append(tuple(ids))
        return real_discover(ids, repository)

    def run(job_id, *, source, _discovery_candidates):
        calls.append((job_id, source, _discovery_candidates))
        if len(calls) == 2:
            stop.set()

    monkeypatch.setattr(cron, "discover_due_candidates", discover)
    monkeypatch.setattr(scheduler, "_stop_event", stop)
    monkeypatch.setattr(scheduler, "_seconds_until_next_due", lambda: 0)
    monkeypatch.setattr(scheduler, "_due_job_ids", lambda: ["one", "two"])
    monkeypatch.setattr(scheduler, "run_employee_cron_job", run)
    scheduler._scheduler_loop()
    assert discovered == [("one", "two")]
    assert [(job, source) for job, source, _ in calls] == [("one", "cron"), ("two", "cron")]
    assert calls[0][2] is not calls[1][2]
    assert all(item.repository is canonical_cron.repository for _, _, item in calls)


@pytest.mark.parametrize("rule", ["current", "missing", "obsolete"])
def test_batch_preserves_malformed_legacy_rows_without_losing_valid_jobs(admission_sessions, rule):
    import json

    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
    from app.db.models import UserPreference
    from app.db.models.agent import AgentTaskRecord

    stamp = utc_now_naive().isoformat()
    job = scheduler.EmployeeCronJob("daily", "clerk", "check", "daily", 9, 0, "UTC", True)
    actor = {"user_id": "2", "tenant_id": "1"}
    repo = SQLAlchemyAgentRunRepository(session_factory=admission_sessions, auto_create=False)
    candidate = {"run_id": "active", "user_id": "2", "message": "original", "metadata": {
        "runtime_context": actor,
        "cron_occurrence": {"job_id": job.job_id, "employee_id": job.employee_id},
    }}
    if rule != "missing":
        candidate["metadata"]["cron_schedule_rule"] = job.schedule_rule if rule == "current" else "obsolete"
    with admission_sessions() as db:
        for model in (UserPreference, AgentTaskRecord, AgentRunRecord):
            model.__table__.create(db.get_bind(), checkfirst=True)
        encoded = json.dumps(candidate).replace('"job_id": "daily"', '"job_id": "stale", "job_id": "daily"')
        for run_id, payload in (("active", encoded), ("damaged", "{")):
            db.add(AgentRunRecord(run_id=run_id, user_id="2", status="queued", message="",
                                  payload_json=payload, created_at=stamp, updated_at=stamp))
            db.add(AgentTaskRecord(task_id=run_id, tenant_id="1", user_id="2", title=run_id,
                                   source="employee_cron", status="queued", active_run_id=run_id,
                                   created_at=stamp, updated_at=stamp))
        db.commit()
    before = cron.registered_contexts(job, repo)
    candidates = cron.discover_due_candidates(["daily", "other"], repo)
    assert before == ([actor] if rule == "current" else [])
    assert cron.registered_contexts(job, repo, candidates["daily"]) == before


def test_discovery_index_migrates_existing_runs_and_tracks_raw_changes(admission_sessions):
    import json

    from sqlalchemy import text

    from app.db.cron_discovery_index import indexed_due_candidates, install, installed, uninstall
    from app.db.models.agent import AgentTaskRecord

    def payload(job):
        return json.dumps({
            "metadata": {"cron_occurrence": {"job_id": job, "employee_id": "employee"}},
            "events": [{"metadata": {"job_id": "unrelated", "note": "nested keys are common"}}],
        }, ensure_ascii=False)

    with admission_sessions() as db:
        for model in (AgentRunRecord, AgentTaskRecord):
            model.__table__.create(db.get_bind(), checkfirst=True)
        bind = db.connection()
        uninstall(bind)
        stamp = utc_now_naive().isoformat()
        db.add(AgentRunRecord(run_id="r", user_id="1", status="queued", message="",
                              payload_json=payload("原始"), created_at=stamp, updated_at=stamp))
        task = AgentTaskRecord(task_id="s", tenant_id="1", user_id="1", title="t", source="employee_cron",
                               status="queued", active_run_id="r", created_at=stamp, updated_at=stamp)
        db.add(task)
        db.flush()
        keys = ["原始", "第二"]
        assert indexed_due_candidates(db, keys) is None
        install(bind)
        install(bind)
        assert installed(bind)
        assert list(indexed_due_candidates(db, keys)) == [(task.id, "原始")]
        # Older services and direct SQL can update just the JSON, including twice within one timestamp.
        db.execute(text("UPDATE agent_runs SET payload_json=:value WHERE run_id='r'"), {"value": payload("第二")})
        assert list(indexed_due_candidates(db, keys)) == [(task.id, "第二")]
        db.execute(text("UPDATE agent_runs SET payload_json=:value WHERE run_id='r'"), {"value": "{"})
        assert list(indexed_due_candidates(db, keys)) == [(task.id, None)]
        db.execute(text("UPDATE agent_runs SET payload_json=:value WHERE run_id='r'"), {"value": '{"metadata": {}}'})
        assert list(indexed_due_candidates(db, keys)) == []
        uninstall(bind)
        assert indexed_due_candidates(db, keys) is None
