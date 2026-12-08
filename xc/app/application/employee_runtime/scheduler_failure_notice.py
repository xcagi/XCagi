"""Project an opted-in original cron failure to its current owner's existing inbox."""

from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import select

from app.application.agent_orchestrator.task_execution_models import same_execution_run
from app.application.employee_runtime import scheduler
from app.application.employee_runtime import scheduler_canonical as cron
from app.application.workflow.workflow_types import plan_from_dict
from app.db.models import NeuroEventLog
from app.db.models.agent import AgentRunRecord, AgentTaskExecutionRecord
from app.db.models.mobile_notification import MobileNotificationOutbox, notification_recipient_scope
from app.db.models.user import Session as UserSession
from app.db.models.user import User
from app.domain.employee.cron_failure_notice import failure_receipt_key
from app.domain.shared_services.user_preference_service import _lock_preference_write
from app.domain.task_lifecycle.control import SessionBook
from app.infrastructure.auth.agent_mod_scope import AgentModAuthorizationError, _bound_actor
from app.utils.time import utc_now_naive

_MARKER = "cron_failure_notice_grant"


def _project(repository, snapshot):
    occurrence = snapshot.metadata.get("cron_occurrence") or {}
    grant = snapshot.metadata.get(_MARKER) or {}
    if not isinstance(occurrence, dict) or not isinstance(grant, dict) or not grant.get("grant"):
        return False
    original = snapshot.metadata.get("runtime_context") or {}
    if not isinstance(original, dict) or not cron.cron_task_correlation(
        snapshot, original, plan_from_dict(snapshot.metadata.get("plan"))
    ):
        return False
    with scheduler._lock:
        scheduler._ensure_jobs_locked()
        job = scheduler._jobs.get(occurrence.get("job_id"))
        if job is None or not job.enabled or job.employee_id != occurrence.get("employee_id"):
            return False
    with repository.transaction() as db:
        # Revocation and opting in share this exact enrollment fence. A failure
        # predating this grant can never become eligible by a later enrollment.
        _lock_preference_write(
            db, cron._REGISTRATION_PREFIX + cron.task_id(job, original), cron._REGISTRATION_KEY
        )
        registration = cron._registration_record(db, job, original, lock=True)
        saved = cron._registration_payload(registration)
        if saved.get("failure_notice_grant") != grant["grant"] or not saved.get("enabled"):
            return False
        context = cron.renew_registered_context(saved["context"])
        cron._assert_registration_matches(
            registration,
            context,
            datetime.fromisoformat(occurrence["scheduled_for"]),
            grant.get("registration_generation", ""),
            job=job,
            new_admission=True,
        )
        owner = db.get(User, int(snapshot.user_id), with_for_update=True)
        session_id = (context.get("_actor_authorization") or {}).get("session_row_id")
        if (
            type(session_id) is not int
            or db.get(UserSession, session_id, with_for_update=True) is None
        ):
            return False
        actor = _bound_actor(context, session=db)
        scope = notification_recipient_scope(owner)
        if str(actor.id) != snapshot.user_id or scope != "tenant:" + str(original.get("tenant_id")):
            return False
        queue = db.get(AgentTaskExecutionRecord, snapshot.run_id, with_for_update={"nowait": True})
        record = db.get(AgentRunRecord, snapshot.run_id, with_for_update={"nowait": True})
        run = repository._record_to_run(record) if record else None
        if (
            queue is None
            or not same_execution_run(run, queue)
            or record.user_id != run.user_id
            or run.status != record.status
            or run.metadata.get(_MARKER) != grant
            or run.metadata.get("cron_occurrence") != occurrence
            or not cron.cron_task_correlation(
                run, original, plan_from_dict(run.metadata.get("plan"))
            )
        ):
            return False
        # Includes original identity binding and live permission for each original tool.
        cron._assert_original(run, job, context)
        receipt = failure_receipt_key(
            queue=queue,
            run=run,
            result_state=cron.child_result_state(run),
            open_effects=SessionBook(db)
            .get("agent", str(queue.tenant_id), run.run_id)
            .get("effects"),
            recipient_scope=scope,
        )
        if receipt is None:
            return False
        if db.query(NeuroEventLog.id).filter_by(audit_key=receipt).first() is not None:
            return False
        display = {"task_id": queue.task_id, "run_id": run.run_id}
        notice = MobileNotificationOutbox(
            user_id=owner.id,
            recipient_scope=scope,
            channel="employee_cron",
            route="",
            title="定时任务执行失败",
            body="请打开任务工作区核对本次执行。",
            data_json=json.dumps(display),
        )
        db.add(notice)
        db.flush()
        db.add(
            NeuroEventLog(
                created_at=utc_now_naive(),
                domain="employee_cron_execution",
                source="employee_scheduler",
                event_type="cron.execution.failure_notice_queued",
                correlation_id=receipt,
                audit_key=receipt,
                side_effect="queued",
                payload=json.dumps(
                    {
                        **display,
                        "notification_id": notice.id,
                        "execution_count": queue.execution_count,
                    }
                ),
            )
        )
    return True


def reconcile_cron_failure_notices(*, repository, stopped, cursor):
    if stopped():
        return 0
    with repository.transaction(read_only=True) as db:
        rows = list(
            db.scalars(
                select(AgentRunRecord.run_id)
                .where(
                    AgentRunRecord.status == "failed",
                    AgentRunRecord.plan_id.startswith("employee-cron-"),
                    AgentRunRecord.run_id > cursor.get("after", ""),
                )
                .order_by(AgentRunRecord.run_id)
                .limit(8)
            )
        )
    if not rows:
        cursor.clear()
    queued = 0
    for run_id in rows:
        if stopped():
            break
        cursor["after"] = run_id
        run = repository.get(run_id)
        if run is None or run.status != "failed":
            continue
        try:
            queued += _project(repository, run)
        except (AgentModAuthorizationError, cron.UnifiedTaskConflictError):
            # An expired/revoked grant or changed enrollment cannot emit a notice.
            continue
    return queued
