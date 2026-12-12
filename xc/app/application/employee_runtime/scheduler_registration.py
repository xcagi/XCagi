"""Persist the original owner enrollment and independent notification grants.

Canonical admission keeps the registration fence and discovery; this writer
uses those same helpers and the original host preference transaction.
"""

from __future__ import annotations

import copy
import json
import uuid
from typing import TYPE_CHECKING, Any

from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
from app.application.employee_runtime import scheduler_canonical as cron
from app.domain.employee.registration_window import window_fields

if TYPE_CHECKING:
    from app.application.employee_runtime.scheduler import EmployeeCronJob


def set_registration(
    job: EmployeeCronJob,
    context: dict[str, Any],
    *,
    enabled: bool,
    repository: SQLAlchemyAgentRunRepository,
    window: dict | None = None,
    notify_on_execution_failure: bool | None = None,
    notify_on_result_ready: bool | None = None,
) -> None:
    """Persist opt-in/out in the existing reserved host preference table; no task is executed."""
    from app.application.agent_orchestrator.approval_grant import authorization_scope_hash
    from app.application.agent_orchestrator.tool_permission import actor_tool_denial
    from app.db.models import UserPreference
    from app.domain.employee.cron_failure_notice import registration_notice_grant
    from app.domain.shared_services.user_preference_service import _lock_preference_write

    cron._assert_context(context)
    from app.application.admin_control.duty_dispatch import (
        management_dispatch_target,
        platform_employee_actor,
    )

    if (
        management_dispatch_target(job.employee_id)
        and job.employee_id != "user-customer-service-officer"
        and not platform_employee_actor(context)
    ):
        raise cron.UnifiedTaskConflictError("管理定时作业需要当前平台管理员授权")
    if enabled and (not job.enabled or "_credential_authorization" in context):
        raise cron.UnifiedTaskConflictError("定时登记需要已启用任务及非委托授权")
    if (
        enabled
        and actor_tool_denial(
            "employee",
            "execute",
            context,
            {
                "employee_id": job.employee_id,
                "task": job.task,
                "input": {},
            },
        )
        is not None
    ):
        raise cron.UnifiedTaskConflictError("当前账号未获定时员工执行权限")
    safe = {
        key: copy.deepcopy(context[key])
        for key in (
            "user_id",
            "tenant_id",
            "actor_id",
            "mod_id",
            "active_mod_id",
            "employee_id",
            "employee_tool_allowlist",
            "mutation_policy",
            "workspace_root",
            "workspace_id",
            "workspace_path",
            "service_source",
            "template_base_dir",
            "route_module",
            "_actor_authorization",
            "_mod_authorization",
        )
        if key in context
    }
    scope_hash = authorization_scope_hash(context)
    if enabled and authorization_scope_hash(safe) != scope_hash:
        raise cron.UnifiedTaskConflictError("当前授权包含不可持续的单次任务凭据")
    owner = cron._REGISTRATION_PREFIX + cron.task_id(job, context)
    with repository.transaction() as db:
        _lock_preference_write(db, owner, cron._REGISTRATION_KEY)
        row = cron._registration_record(db, job, context, lock=True)
        old = cron._registration_payload(row)
        bounds = (
            window_fields(old, window)
            if enabled
            else {k: old.get(k) for k in ("effective_start", "effective_end")}
        )
        # Renewing the same enrollment must not erase an already due occurrence.
        unchanged = (
            enabled
            and old.get("enabled") is True
            and all(old.get(key) == value for key, value in bounds.items())
            and old.get("scope_hash") == scope_hash
            and cron.registered_schedule_matches(old, job)
            and isinstance(old.get("registered_at"), str)
        )
        registered_at = (
            old["registered_at"] if unchanged else cron.datetime.now(cron.UTC).isoformat()
        )
        generation = cron._registration_generation(old) if unchanged else uuid.uuid4().hex
        if (
            notify_on_execution_failure is not None
            and type(notify_on_execution_failure) is not bool
        ):
            raise cron.UnifiedTaskConflictError("失败提醒需要登记负责人明确选择")
        notice_grant = registration_notice_grant(
            enabled=enabled,
            same_enrollment=unchanged,
            previous=old.get("failure_notice_grant"),
            requested=notify_on_execution_failure,
        )
        if notify_on_result_ready is not None and type(notify_on_result_ready) is not bool:
            raise cron.UnifiedTaskConflictError("结果提醒需要登记负责人明确选择")
        result_grant = registration_notice_grant(
            enabled=enabled,
            same_enrollment=unchanged,
            previous=old.get("result_notice_grant"),
            requested=notify_on_result_ready,
        )
        value = json.dumps(
            {
                "enabled": enabled,
                "job_id": job.job_id,
                "employee_id": job.employee_id,
                "registered_at": registered_at,
                "scope_hash": scope_hash,
                "generation": generation,
                "weekdays": list(job.weekdays),
                "schedule_rule": job.schedule_rule,
                **(
                    {"monthdays": list(job.monthdays), "monthly_rule": job.monthly_rule}
                    if job.monthdays
                    else {}
                ),
                "context": safe if enabled else {},
                **bounds,
                **({"failure_notice_grant": notice_grant} if notice_grant else {}),
                **({"result_notice_grant": result_grant} if result_grant else {}),
            },
            allow_nan=False,
        )
        if row is None:
            db.add(
                UserPreference(
                    user_id=owner, preference_key=cron._REGISTRATION_KEY, preference_value=value
                )
            )
        else:
            row.preference_value = value
