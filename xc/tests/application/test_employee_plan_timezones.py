"""Per-plan local slots and owner enrollment on the original SQL admission path."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.application.employee_runtime import scheduler
from app.application.employee_runtime import scheduler_canonical as cron
from app.application.employee_runtime.scheduler_execution import _latest_due_slot
from app.db.models import UserPreference
from app.db.models.agent import AgentRunRecord
from tests.application.test_employee_monthly_admission import (
    admission_sessions as admission_sessions,
)
from tests.application.test_employee_monthly_admission import trusted_actor as trusted_actor
from tests.application.test_employee_runtime_scheduler import _reset_scheduler as _reset_scheduler
from tests.application.test_employee_runtime_scheduler import canonical_cron as canonical_cron


def manifest(zone):
    return {
        "employee_config_v2": {
            "metadata": {
                "schedule": {
                    "enabled": True,
                    "hour": 9,
                    "minute": 0,
                    "timezone": zone,
                }
            }
        }
    }


def test_original_local_slot_helpers_use_each_plan_zone():
    host = ZoneInfo("Asia/Shanghai")
    instant = datetime(2026, 12, 11, 16, tzinfo=UTC)
    jobs = [
        scheduler._job_from_manifest(name, manifest(zone), host)
        for name, zone in [("tokyo", "Asia/Tokyo"), ("ny", "America/New_York")]
    ]
    assert [j.timezone for j in jobs] == ["Asia/Tokyo", "America/New_York"]
    assert [_latest_due_slot(j, instant).astimezone(UTC).hour for j in jobs] == [0, 14]
    assert [j.to_dict()["schedule_rule"] for j in jobs] == [j.schedule_rule for j in jobs]
    no_zone = manifest("UTC")
    del no_zone["employee_config_v2"]["metadata"]["schedule"]["timezone"]
    inherited = scheduler._job_from_manifest("default", no_zone, host)
    assert inherited.timezone == "Asia/Shanghai" and not inherited.timezone_explicit


@pytest.mark.parametrize(
    "instant,expected",
    [
        ("2026-03-08T07:45:00+00:00", "2026-03-08T07:30:00+00:00"),
        ("2026-11-01T06:45:00+00:00", "2026-11-01T05:30:00+00:00"),
    ],
)
def test_explicit_zone_uses_original_dst_gap_and_first_fold(instant, expected):
    data = manifest("America/New_York")
    data["employee_config_v2"]["metadata"]["schedule"].update(
        hour=2 if "03-08" in instant else 1, minute=30
    )
    job = scheduler._job_from_manifest("dst", data, ZoneInfo("Asia/Tokyo"))
    assert _latest_due_slot(job, datetime.fromisoformat(instant)).astimezone(
        UTC
    ) == datetime.fromisoformat(expected)


def test_confirmed_daily_rule_invalidates_time_zone_and_legacy_record(canonical_cron):
    case = canonical_cron
    job = scheduler._jobs["daily-orchestrator"]
    context = case.actor.context
    job.timezone = "Asia/Tokyo"
    job.timezone_explicit = True
    job.hour = 9
    job.minute = 0
    job.next_run_at = scheduler._initial_scheduled_run(
        datetime.now(ZoneInfo(job.timezone)) + timedelta(days=1), 9, 0
    )
    register = lambda **kw: scheduler.set_employee_cron_registration(
        job.job_id, enabled=True, runtime_context=context, **kw
    )
    assert register()["error_code"] == "employee_cron_rule_changed"
    assert register(schedule_rule=job.schedule_rule)["success"]
    with case.repository.transaction(read_only=True) as db:
        before = cron._registration_payload(cron._registration_record(db, job, context))
    assert before["schedule_rule"] == job.schedule_rule
    for updated in (
        replace(job, hour=10),
        replace(job, timezone="America/New_York"),
        replace(job, weekdays=(1, 3)),
        replace(job, task="new task"),
    ):
        assert not cron.registered_schedule_matches(before, updated)
    with case.repository.transaction() as db:
        row = cron._registration_record(db, job, context)
        payload = cron._registration_payload(row)
        payload.pop("schedule_rule")
        import json

        row.preference_value = json.dumps(payload)
    assert (
        cron.registration_details(job, context, case.repository)["registration_status"]
        == "confirmation_required"
    )
    assert cron.registered_contexts(job, case.repository) == []
    assert register(schedule_rule=job.schedule_rule)["success"]
    with case.repository.transaction(read_only=True) as db:
        after = cron._registration_payload(cron._registration_record(db, job, context))
    assert after["generation"] != before["generation"]
    assert datetime.fromisoformat(after["registered_at"]) >= datetime.fromisoformat(
        before["registered_at"]
    )


def test_two_original_sql_series_keep_local_slots_and_frozen_receipts(canonical_cron):
    case = canonical_cron
    context = case.actor.context
    template = scheduler._jobs["daily-orchestrator"]
    receipts = []
    for key, zone in [("tokyo", "Asia/Tokyo"), ("new-york", "America/New_York")]:
        job = replace(template, job_id=key, timezone=zone, timezone_explicit=True, hour=9, minute=0)
        job.next_run_at = scheduler._initial_scheduled_run(
            datetime.now(ZoneInfo(zone)) + timedelta(days=1), 9, 0
        )
        scheduler._jobs[key] = job
        assert scheduler.set_employee_cron_registration(
            key, enabled=True, runtime_context=context, schedule_rule=job.schedule_rule
        )["success"]
        generation = cron.registered_contexts(job, case.repository)[0][
            "_cron_registration_generation"
        ]
        receipt = cron.submit_occurrence(
            job,
            task=job.task,
            payload={},
            context=dict(context),
            scheduled_for=job.next_run_at,
            repository=case.repository,
            queue=case.queue,
            automatic=True,
            registration_generation=generation,
        )
        assert receipt["execution_state"] == "waiting_approval"
        saved = case.repository.get(receipt["run_id"])
        assert datetime.fromisoformat(
            saved.metadata["cron_occurrence"]["scheduled_for"]
        ) == job.next_run_at.astimezone(UTC)
        frozen = saved.metadata["cron_schedule_rule"]
        changed = replace(job, hour=10)
        same = cron.submit_occurrence(
            changed,
            task=changed.task,
            payload={},
            context=dict(context),
            scheduled_for=job.next_run_at,
            repository=case.repository,
            queue=case.queue,
            automatic=True,
            registration_generation=generation,
        )
        assert same["run_id"] == receipt["run_id"] and same["deduplicated"]
        assert case.repository.get(receipt["run_id"]).metadata["cron_schedule_rule"] == frozen
        assert (
            cron.registration_details(changed, context, case.repository)["registration_status"]
            == "confirmation_required"
        )
        receipts.append(receipt)
    assert receipts[0]["task_id"] != receipts[1]["task_id"]
    with case.actor.factory() as db:
        assert (
            db.query(AgentRunRecord).count() == 2
            and db.query(UserPreference).filter_by(preference_key=cron._REGISTRATION_KEY).count()
            == 2
        )
    assert case.queue.claim("forbidden-without-approval", lease_seconds=60) is None


@pytest.mark.parametrize("old_digest", [None, "obsolete"])
def test_legacy_inferred_owner_requires_current_plan_digest(canonical_cron, old_digest):
    import json

    case = canonical_cron
    job = scheduler._jobs["daily-orchestrator"]
    context = case.actor.context
    original = case.invoke()["result"]
    with case.actor.factory.begin() as db:
        preference = cron._registration_record(db, job, context)
        if preference is not None:
            db.delete(preference)
        row = db.get(AgentRunRecord, original["run_id"])
        payload = json.loads(row.payload_json)
        if old_digest is None:
            payload["metadata"].pop("cron_schedule_rule", None)
        else:
            payload["metadata"]["cron_schedule_rule"] = old_digest
        row.payload_json = json.dumps(payload)
    listed = next(
        item
        for item in scheduler.get_employee_cron_jobs(runtime_context=context)
        if item["job_id"] == job.job_id
    )
    assert listed["registration_enabled"] is False
    assert listed["registration_required"] is True
    assert listed["registration_status"] == "confirmation_required"
    assert listed["result"]["run_id"] == original["run_id"]
    assert cron.registered_contexts(job, case.repository) == []
    assert scheduler.set_employee_cron_registration(
        job.job_id, enabled=True, runtime_context=context, schedule_rule=job.schedule_rule
    )["success"]


@pytest.mark.parametrize(
    "monthdays,expected",
    [
        ((), datetime(2025, 3, 9, 13, tzinfo=UTC)),
        ((1, 15), datetime(2025, 3, 1, 14, tzinfo=UTC)),
    ],
)
def test_tokyo_morning_requires_latest_elapsed_new_york_slot(monkeypatch, monthdays, expected):
    from app.application.employee_runtime.scheduler_execution import _dependencies_ready

    upstream = scheduler.EmployeeCronJob(
        "up",
        "up",
        "work",
        "monthly" if monthdays else "daily",
        9,
        0,
        "America/New_York",
        True,
        weekdays=() if monthdays else scheduler.DAILY_WEEKDAYS,
        monthdays=monthdays,
    )
    tokyo = datetime(2025, 3, 10, 9, tzinfo=ZoneInfo("Asia/Tokyo"))
    receipts = set()

    def succeeded(job, actor, repo, scheduled_for):
        assert job is upstream
        assert scheduled_for.astimezone(UTC) == expected
        return scheduled_for in receipts

    monkeypatch.setattr(cron, "dependency_succeeded", succeeded)
    assert not _dependencies_ready([upstream], {}, None, tokyo)
    receipts.add(expected)
    assert _dependencies_ready([upstream], {}, None, tokyo)
