"""Execution and outcome handling for employee scheduler jobs."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.domain.task_lifecycle.results import (
    execution_result_envelopes,
    execution_result_pending_state,
)
from app.utils.operational_errors import BOUNDARY_ERRORS, RECOVERABLE_ERRORS

if TYPE_CHECKING:
    from app.application.employee_runtime.scheduler import EmployeeCronJob
logger = logging.getLogger(__name__)


def _facade() -> Any:
    from app.application.employee_runtime import scheduler

    return scheduler


def _admission_refusal(error: str, **fields: Any) -> tuple[bool, dict[str, Any], str]:
    payload = {"success": False, "error": error, "retryable": False}
    payload.update(fields)
    return False, payload, error


def _manual_session_context(
    session_id: str | None, user_id: int, context: dict[str, Any]
) -> dict[str, Any]:
    """Bind only the official live session; never take identity from input_data."""
    from app.application.facades.session_facade import get_session_service

    identifier = str(session_id or "").strip()
    user = (
        get_session_service().validate_session(identifier)
        if identifier and int(user_id or 0) > 0
        else None
    )
    tenant = getattr(user, "tenant_id", None) if user is not None else None
    if user is None or int(user.id) != int(user_id) or tenant is None:
        return context
    if context.get("tenant_id") is not None and str(context["tenant_id"]) != str(tenant):
        return context
    from app.infrastructure.auth.agent_mod_scope import (
        AgentModAuthorizationError,
        bind_agent_actor_scope,
        bind_agent_mod_scope,
    )

    mod_id = str(context.get("mod_id") or context.get("active_mod_id") or "")
    try:
        binding = bind_agent_actor_scope(
            session_id=identifier, user_id=str(user.id),
            execution_tenant_id=str(tenant), mod_id=mod_id,
        )
        bound = {**context, "user_id": int(user.id), "tenant_id": int(tenant),
                 "session_id": identifier, "_actor_authorization": binding}
        if mod_id:
            bound["_mod_authorization"] = bind_agent_mod_scope(
                session_id=identifier, user_id=str(user.id), mod_id=mod_id,
            )
        return bound
    except (AgentModAuthorizationError, *RECOVERABLE_ERRORS):
        return context


def _execute_job_task(
    job: EmployeeCronJob,
    *,
    task: str | None,
    input_data: dict[str, Any] | None,
    user_id: int,
    workspace_root: str | None,
    session_id: str | None,
    source: str,
    runtime_context: dict[str, Any] | None = None,
) -> tuple[bool, dict[str, Any], str]:
    """Admit the frozen occurrence; only the shared dispatcher executes tools."""
    from app.application.agent_orchestrator.run_repository import get_agent_run_repository
    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
    from app.application.agent_orchestrator.task_execution_repository import (
        get_task_execution_repository,
    )
    from app.application.agent_orchestrator.task_execution_sql_repository import (
        SQLAlchemyTaskExecutionRepository,
    )
    from app.application.agent_orchestrator.unified_task import UnifiedTaskConflictError
    from app.application.employee_runtime.scheduler_canonical import submit_occurrence

    context = dict(runtime_context or {})
    if source == "manual" and (
        str(context.get("user_id") or "") != str(user_id)
        or not context.get("tenant_id")
        or not isinstance(context.get("_actor_authorization"), dict)
    ):
        context = _manual_session_context(session_id, user_id, context)
    if source != "manual":
        from app.application.tenant_workspace_prefs import workspace_life_identity
        from app.infrastructure.auth.agent_mod_scope import validate_actor_context
        from app.mod_sdk.product_plane import automatic_employee_runtime_enabled

        try:
            from app.application.employee_runtime.scheduler_canonical import renew_registered_context

            context = renew_registered_context(context)
            if validate_actor_context(context) is not None:
                raise ValueError("scheduled_actor_reauthorization_required")
            # Management employees use their original actor scope, not enterprise Life identity.
            if not automatic_employee_runtime_enabled():
                identity = workspace_life_identity(user_id)
                if identity is None or str(identity["tenant_id"]) != str(context.get("tenant_id")):
                    raise ValueError("scheduled_enterprise_actor_missing")
        except RECOVERABLE_ERRORS as exc:
            error = f"定时任务的原账号无法核验，任务尚未开始：{exc}"
            return _admission_refusal(
                error,
                error_code="scheduled_actor_unavailable",
                execution={"outcome": "not_executed", "committed": False},
            )
    if str(context.get("user_id") or "") != str(user_id) or not context.get("tenant_id"):
        error = "定时任务缺少可信账号与租户绑定，任务尚未执行"
        return _admission_refusal(
            error,
            error_code="employee_cron_identity_required",
            execution_state="blocked",
            execution={"outcome": "not_executed", "committed": False},
        )
    try:
        if workspace_root:
            if context.get("workspace_root") not in {None, "", workspace_root}:
                raise UnifiedTaskConflictError("定时任务的工作区与可信绑定不一致")
            context["workspace_root"] = workspace_root
        repository, queue = get_agent_run_repository(), get_task_execution_repository()
        if not isinstance(repository, SQLAlchemyAgentRunRepository) or not isinstance(
            queue, SQLAlchemyTaskExecutionRepository
        ):
            raise UnifiedTaskConflictError("定时任务需要统一的 SQL 任务与执行队列")
        if (scheduled_for := job.next_run_at) is None:
            raise UnifiedTaskConflictError("定时任务缺少冻结的计划时间")
        result = submit_occurrence(
            job,
            task=task or job.task,
            payload=dict(input_data or {}),
            context=context,
            scheduled_for=scheduled_for,
            repository=repository,
            queue=queue,
            automatic=source == "cron",
        )
        return (
            bool(result["success"]),
            result,
            "" if result["success"] else "请读取或处理原定时任务",
        )
    except UnifiedTaskConflictError as exc:
        return _admission_refusal(
            str(exc),
            error_code="employee_cron_scope_conflict",
            execution_state="blocked",
            execution={"outcome": "not_executed", "committed": False},
        )
    except RECOVERABLE_ERRORS:
        logger.exception("employee cron admission unavailable")
        error = "定时任务状态暂不可核对，请读取原任务，勿重新派发"
        return _admission_refusal(error, execution_state="unknown", reconciliation_required=True)


def _apply_job_outcome(
    job: EmployeeCronJob,
    *,
    ok: bool,
    error: str,
    duration_ms: float,
    finished: datetime,
    result: dict[str, Any] | None = None,
) -> None:
    """Project one scoped receipt onto a response copy; never schedule retries."""
    job.running = False
    job.runs_total += 1
    job.last_run_at = finished
    job.last_duration_ms = duration_ms
    pending = execution_result_pending_state(result or {})
    job.pending_execution = {}
    if pending:
        job.last_status = pending
        job.last_error = "原任务尚未完成或结果待核对，请处理原任务，不可重新派发。"
        job.retry_count = 0
        job.next_retry_at = job.next_run_at = None
        job.pending_execution = {"execution_state": pending}
        for envelope in execution_result_envelopes(result or {}):
            for key in ("run_id", "agent_run_id", "task_id", "execution_id"):
                value = envelope.get(key)
                if isinstance(value, (str, int)) and not isinstance(value, bool) and value:
                    job.pending_execution.setdefault(key, str(value))
    elif ok:
        job.success_count += 1
        job.last_status = "success"
        job.last_error = ""
        job.retry_count = 0
        job.next_retry_at = None
        _facade()._last_error = ""
    else:
        job.failure_count += 1
        job.last_error = error or "employee task failed"
        _facade()._last_error = job.last_error
        if (result or {}).get("error_code") == "scheduled_actor_unavailable" or (
            _facade()._is_non_retryable_configuration_error(job.last_error)
        ):
            job.last_status = "blocked_config"
            job.retry_count = 0
            job.next_retry_at = None
            logger.warning("employee cron job blocked by configuration job_id=%s", job.job_id)
        else:
            job.last_status = "failed"
            job.retry_count = 0
            job.next_retry_at = None
    if pending or job.last_status in {"blocked_config", "failed"}:
        _facade()._invoke_alert_hook(job.job_id, job.last_error, job.to_dict())
    if pending:
        return
    if job.enabled:
        try:
            tz = ZoneInfo(job.timezone or "UTC")
        except ZoneInfoNotFoundError:
            tz = ZoneInfo("UTC")
        job.next_run_at = _facade()._next_daily_run(datetime.now(tz), job.hour, job.minute)


def run_employee_cron_job(
    job_id: str,
    *,
    task: str | None = None,
    input_data: dict[str, Any] | None = None,
    user_id: int = 0,
    workspace_root: str | None = None,
    session_id: str | None = None,
    source: str = "manual",
    runtime_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Submit one configured occurrence under the original SQL task identity.

    In-memory jobs contain schedule configuration only. Restart, parallel callers
    and a different tenant must all consult their own canonical task/run.
    """
    import copy

    from app.application.agent_orchestrator.run_repository import get_agent_run_repository
    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
    from app.application.employee_runtime.scheduler_canonical import registered_contexts

    jid = str(job_id or "").strip()
    with _facade()._lock:
        _facade()._ensure_jobs_locked()
        configured = _facade()._jobs.get(jid)
        if configured is None:
            return {"success": False, "error": f"unknown employee cron job: {jid}"}
        if source == "cron" and not configured.enabled:
            return {
                "success": False,
                "error_code": "employee_cron_disabled",
                "error": "定时员工已停用，不允许自动派发",
            }
        job = copy.deepcopy(configured)
        if job.next_run_at is None:
            job.next_run_at = _facade()._initial_daily_run(
                datetime.now(ZoneInfo(job.timezone or "UTC")), job.hour, job.minute
            )
        if source == "manual":
            job.next_run_at = _facade()._manual_daily_slot(
                job, datetime.now(ZoneInfo(job.timezone or "UTC"))
            )
    if source == "cron" and runtime_context is None:
        repository = get_agent_run_repository()
        if not isinstance(repository, SQLAlchemyAgentRunRepository):
            raise ValueError("定时任务需要统一 SQL 事实源")
        contexts = registered_contexts(job, repository)
        results = []
        for context in contexts:
            try:
                results.append(run_employee_cron_job(
                    jid, source="cron", user_id=int(context["user_id"]),
                    runtime_context=context, workspace_root=context.get("workspace_root"),
                ))
            except BOUNDARY_ERRORS:
                logger.exception("employee cron scope admission failed job_id=%s", jid)
                results.append({"success": False, "error_code": "employee_cron_scope_unavailable"})
        # A SQL receipt for this exact slot proves admission, not business success.
        # Keep the same slot on transient failures or while an older run is unresolved.
        due = job.next_run_at.astimezone(UTC).isoformat()
        admitted = all(
            row.get("result", {}).get("run_id")
            and row["result"].get("scheduled_for") == due
            for row in results
        )
        now = datetime.now(ZoneInfo(job.timezone or "UTC"))
        with _facade()._lock:
            current = _facade()._jobs.get(jid)
            if current is configured and current.next_run_at == job.next_run_at:
                if admitted:
                    current.next_run_at = _facade()._next_daily_run(now, job.hour, job.minute)
                    current.admission_retry_at = None
                else:
                    current.admission_retry_at = now + timedelta(seconds=60)
            status = (current or configured).to_dict()
        return {
            "success": bool(results) and all(row["success"] for row in results),
            "admitted": bool(results) and admitted,
            "job": status,
            "registered_scopes": len(results),
            **({"error_code": "employee_cron_registration_required"} if not results else {}),
        }
    started = datetime.now(UTC)
    ok, result, error = _facade()._execute_job_task(
        job,
        task=task,
        input_data=input_data,
        user_id=user_id,
        workspace_root=workspace_root,
        session_id=session_id,
        source=source,
        runtime_context=runtime_context,
    )
    finished = datetime.now(UTC)
    _facade()._apply_job_outcome(
        job,
        ok=ok,
        error=error,
        duration_ms=round((finished - started).total_seconds() * 1000, 1),
        finished=finished,
        result=result,
    )
    output = {"success": ok, "job": job.to_dict(), "result": result}
    if execution_result_pending_state(result):
        output["error_code"] = "employee_cron_pending_execution"
    return output
