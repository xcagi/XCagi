"""Local daily triggers; canonical SQL tasks own admission, execution and recovery.

支持两类 job 来源：
1. 环境变量配置的 ``daily-orchestrator``（向后兼容，默认 8:15 Asia/Shanghai）
2. ``_employees/<id>/manifest.json`` 中 ``employee_config_v2.metadata.schedule``
   声明的定时员工（未声明的员工不加入调度）

失败、审批、重试及租约由原 AgentRun 与共享执行队列处理。
内存 job 只保存调度配置，不保存任何账号的权威执行状态。
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.utils.operational_errors import BOUNDARY_ERRORS, RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)

# 告警钩子签名：(job_id, error_message, job_dict) -> None
AlertHook = Callable[[str, str, dict[str, Any]], None]


def _truthy(raw: Any, *, default: bool) -> bool:
    if raw is None:
        return default
    val = str(raw).strip().lower()
    if not val:
        return default
    return val in {"1", "true", "yes", "y", "on", "enabled"}


def _auto_cron_enabled() -> bool:
    return _truthy(os.environ.get("MODSTORE_EMPLOYEE_AUTO_CRON_ENABLED"), default=True)


def _int_env(name: str, default: int, *, minimum: int, maximum: int) -> int:
    try:
        value = int(str(os.environ.get(name, default)).strip())
    except (TypeError, ValueError):
        value = default
    return max(minimum, min(maximum, value))


def _timezone() -> ZoneInfo:
    name = (
        os.environ.get("MODSTORE_DAILY_ORCHESTRATOR_TZ") or os.environ.get("TZ") or "Asia/Shanghai"
    )
    try:
        return ZoneInfo(str(name))
    except ZoneInfoNotFoundError:
        return ZoneInfo("UTC")


DAILY_WEEKDAYS = (1, 2, 3, 4, 5, 6, 7)


def _calendar_slots(
    now: datetime,
    hour: int,
    minute: int,
    weekdays: tuple[int, ...],
    monthdays: tuple[int, ...],
    direction: int = 1,
) -> Iterator[datetime]:
    # 31st to the next 31st is at most 61 days. Skip a missing local date
    # (zone change) rather than moving an opt-in to a different day.
    for offset in range(93 if monthdays else 8):
        day = now + timedelta(days=direction * offset)
        enabled = day.day in monthdays if monthdays else day.isoweekday() in weekdays
        if enabled:
            slot = _initial_daily_run(day, hour, minute)
            if not monthdays or slot.date() == day.date():
                yield slot
    raise ValueError("employee cron has no enabled calendar slot")


def _initial_scheduled_run(
    now: datetime,
    hour: int,
    minute: int,
    weekdays: tuple[int, ...] = DAILY_WEEKDAYS,
    monthdays: tuple[int, ...] = (),
) -> datetime:
    """Today's configured slot, or the next enabled local calendar day."""
    return next(_calendar_slots(now, hour, minute, weekdays, monthdays))


def _next_daily_run(
    now: datetime,
    hour: int,
    minute: int,
    weekdays: tuple[int, ...] = DAILY_WEEKDAYS,
    monthdays: tuple[int, ...] = (),
) -> datetime:
    return next(
        slot
        for slot in _calendar_slots(now, hour, minute, weekdays, monthdays)
        if slot.astimezone(UTC) > now.astimezone(UTC)
    )


def _initial_daily_run(now: datetime, hour: int, minute: int) -> datetime:
    """Use the first occurrence of an ambiguous time and shift gaps forward."""
    local = now.replace(hour=hour, minute=minute, second=0, microsecond=0, fold=0)
    return local.astimezone(UTC).astimezone(now.tzinfo)


def _latest_daily_run(
    now: datetime,
    hour: int,
    minute: int,
    weekdays: tuple[int, ...] = DAILY_WEEKDAYS,
    monthdays: tuple[int, ...] = (),
) -> datetime:
    return next(
        slot
        for slot in _calendar_slots(now, hour, minute, weekdays, monthdays, -1)
        if slot.astimezone(UTC) <= now.astimezone(UTC)
    )


def _manual_daily_slot(job: EmployeeCronJob, now: datetime) -> datetime:
    """Manual verification must never consume an upcoming automatic slot."""
    latest = _latest_daily_run(now, job.hour, job.minute, job.weekdays, job.monthdays)
    if (
        job.next_run_at is not None
        and job.accepts_slot(job.next_run_at)
        and job.next_run_at.astimezone(UTC) < latest.astimezone(UTC)
    ):
        return job.next_run_at
    return latest


def _is_non_retryable_configuration_error(error: str) -> bool:
    text = str(error or "").casefold()
    if not text:
        return False
    return (
        "employee_llm_not_configured" in text
        or "未配置 llm" in text
        or "未配置 openai_api_key" in text
        or "online 模式下无法调用云端大模型" in text
        or "宿主未配置" in text
    )


@dataclass
class EmployeeCronJob:
    job_id: str
    employee_id: str
    task: str
    schedule: str
    hour: int
    minute: int
    timezone: str
    enabled: bool
    next_run_at: datetime | None = None
    running: bool = False
    runs_total: int = 0
    success_count: int = 0
    failure_count: int = 0
    last_run_at: datetime | None = None
    last_status: str = "never"  # never/running/success/failed/retrying/blocked_config
    last_error: str = ""
    last_duration_ms: float | None = None
    # 失败重试
    max_retries: int = 0
    retry_count: int = 0
    next_retry_at: datetime | None = None
    pending_execution: dict[str, str] = field(default_factory=dict)
    # 来源标记（env / manifest）
    source: str = "env"
    depends_on: list[str] = field(default_factory=list)
    schedule_depends_on: list[str] = field(default_factory=list)
    weekdays: tuple[int, ...] = DAILY_WEEKDAYS
    monthdays: tuple[int, ...] = ()
    timezone_explicit: bool = False

    @property
    def schedule_rule(self) -> str:
        """Bind new enrollment to the current local calendar, never infer old consent."""
        from app.utils.path_io.json_records import canonical_digest

        return canonical_digest(
            [
                self.job_id,
                self.employee_id,
                self.task,
                self.hour,
                self.minute,
                self.timezone,
                list(self.weekdays),
                list(self.monthdays),
                self.schedule_depends_on,
            ]
        )

    @property
    def monthly_rule(self) -> str | None:
        if not self.monthdays:
            return None
        from app.utils.path_io.json_records import canonical_digest

        return canonical_digest(
            [
                self.job_id,
                self.employee_id,
                self.task,
                self.hour,
                self.minute,
                self.timezone,
                list(self.monthdays),
                self.schedule_depends_on,
            ]
        )

    def accepts_slot(self, slot: datetime) -> bool:
        local = slot.astimezone(ZoneInfo(self.timezone or "UTC"))
        if not self.monthdays:
            return local.isoweekday() in self.weekdays
        return local.day in self.monthdays and (
            _initial_daily_run(local, self.hour, self.minute).astimezone(UTC)
            == slot.astimezone(UTC)
        )

    def to_dict(self) -> dict[str, Any]:
        next_run = self.next_run_at.isoformat() if self.next_run_at else None
        last_run = self.last_run_at.isoformat() if self.last_run_at else None
        next_retry = self.next_retry_at.isoformat() if self.next_retry_at else None
        enabled = self.enabled and _auto_cron_enabled()
        if not enabled:
            state = "disabled"
        elif self.running:
            state = "running"
        elif self.pending_execution:
            state = self.last_status
        elif self.last_status == "blocked_config":
            state = "blocked_config"
        elif self.next_retry_at is not None:
            state = "retrying"
        elif self.next_run_at:
            state = "scheduled"
        else:
            state = "stopped"
        return {
            "job_id": self.job_id,
            "id": self.job_id,
            "employee_id": self.employee_id,
            "task": self.task,
            "schedule": self.schedule,
            "hour": self.hour,
            "minute": self.minute,
            "timezone": self.timezone,
            "schedule_rule": self.schedule_rule,
            "weekdays": list(self.weekdays),
            **(
                {"monthdays": list(self.monthdays), "monthly_rule": self.monthly_rule}
                if self.monthdays
                else {}
            ),
            "enabled": enabled,
            "running": self.running,
            "state": state,
            "next_run_at": next_run,
            "next_run_time": next_run,
            "last_run_at": last_run,
            "last_status": self.last_status,
            "last_error": self.last_error,
            "last_duration_ms": self.last_duration_ms,
            "runs_total": self.runs_total,
            "success_count": self.success_count,
            "failure_count": self.failure_count,
            "max_retries": self.max_retries,
            "execution_retry_policy": "canonical_agent_run_only",
            "admission_recheck_policy": "bounded_backoff",
            "retry_count": self.retry_count,
            "next_retry_at": next_retry,
            "admission_retry_at": next_retry,
            "pending_execution": dict(self.pending_execution),
            "source": self.source,
            "depends_on": list(self.depends_on),
            "schedule_depends_on": list(self.schedule_depends_on),
        }


_lock = threading.RLock()
_stop_event = threading.Event()
_thread: threading.Thread | None = None
_jobs: dict[str, EmployeeCronJob] = {}
_started = False
_last_error = ""
_alert_hook: AlertHook | None = None


from app.application.employee_runtime.scheduler_discovery import (
    _configured_jobs as _configured_jobs,
)
from app.application.employee_runtime.scheduler_discovery import (
    _discover_manifest_jobs as _discover_manifest_jobs,
)
from app.application.employee_runtime.scheduler_discovery import _employees_root as _employees_root
from app.application.employee_runtime.scheduler_discovery import (
    _job_from_manifest as _job_from_manifest,
)
from app.application.employee_runtime.scheduler_discovery import (
    _parse_manifest_schedule as _parse_manifest_schedule,
)
from app.application.employee_runtime.scheduler_execution import (
    _apply_job_outcome as _apply_job_outcome,
)
from app.application.employee_runtime.scheduler_execution import (
    _execute_job_task as _execute_job_task,
)
from app.application.employee_runtime.scheduler_execution import (
    run_employee_cron_job as run_employee_cron_job,
)

# ---------------------------------------------------------------------------
# 调度状态管理
# ---------------------------------------------------------------------------


def refresh_employee_scheduler_jobs() -> dict[str, Any]:
    """Rebuild local employee cron jobs from env flags + manifest discovery."""
    with _lock:
        # Discover into a temporary mapping. A failed scan must not clear live jobs.
        discovered = _discover_jobs()
        for job_id, job in discovered.items():
            previous = _jobs.get(job_id)
            if previous:
                _inherit_job_state(job, previous)
        _jobs.clear()
        _jobs.update(discovered)
    return get_employee_scheduler_status()


def _inherit_job_state(job: EmployeeCronJob, previous: EmployeeCronJob) -> None:
    """Keep the frozen due time for an unchanged schedule, never account state."""
    if (
        job.enabled
        and previous.enabled
        and (job.hour, job.minute, job.timezone, job.weekdays, job.monthly_rule)
        == (
            previous.hour,
            previous.minute,
            previous.timezone,
            previous.weekdays,
            previous.monthly_rule,
        )
    ):
        job.next_run_at = previous.next_run_at or job.next_run_at
        job.next_retry_at = previous.next_retry_at
        job.retry_count = previous.retry_count


def _discover_jobs() -> dict[str, EmployeeCronJob]:
    jobs = dict(_configured_jobs())
    for job_id, job in _discover_manifest_jobs().items():
        jobs.setdefault(job_id, job)
    return jobs


def _ensure_jobs_locked() -> None:
    if not _jobs:
        _jobs.update(_discover_jobs())


def _restore_today_due_slot(job: EmployeeCronJob, now: datetime) -> None:
    """Recover today's elapsed slot on process startup, not historical backfill.

    Canonical SQL admission only dispatches already registered owners and fences
    old, pending and already admitted occurrences. Never invent an owner.
    """
    if not job.enabled or job.next_run_at is None:
        return
    today = _initial_daily_run(now, job.hour, job.minute)
    if (
        job.accepts_slot(today)
        and today.date() == now.date()
        and today.astimezone(UTC) <= now.astimezone(UTC) < job.next_run_at.astimezone(UTC)
        and job.next_run_at.date() > today.date()
    ):
        job.next_run_at = today


def get_employee_cron_jobs(
    *, runtime_context: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    import copy

    with _lock:
        _ensure_jobs_locked()
        jobs = [copy.deepcopy(job) for job in sorted(_jobs.values(), key=lambda item: item.job_id)]
    if runtime_context is None:
        return [job.to_dict() for job in jobs]
    from app.application.agent_orchestrator.run_repository import get_agent_run_repository
    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
    from app.application.employee_runtime.scheduler_canonical import (
        occurrence_stats,
        read_occurrence,
        registration_details,
    )
    from app.application.employee_runtime.scheduler_scoped_admission import scoped_status
    from app.domain.task_lifecycle.results import execution_result_pending_state

    repository = get_agent_run_repository()
    if not isinstance(repository, SQLAlchemyAgentRunRepository):
        raise ValueError("定时任务需要统一 SQL 事实源")
    result = []
    for job in jobs:
        original = read_occurrence(job, runtime_context, repository)
        registration = registration_details(job, runtime_context, repository)
        registered = registration.get("registration_enabled")
        restricted = bool(job.monthdays)
        if original is not None:
            restricted |= bool(original.pop("requires_explicit_registration", False))
        if registered is None and restricted:
            registered = False
            if original is not None:
                registration["registration_status"] = "confirmation_required"
        if original is not None:
            stats = occurrence_stats(job, runtime_context, repository)
            job.runs_total = stats["runs_total"]
            job.success_count = stats["success_count"]
            job.failure_count = stats["failure_count"]
            if stats["last_run_at"]:
                job.last_run_at = datetime.fromisoformat(stats["last_run_at"])
            job.last_status = "success" if original["success"] else original["execution_state"]
            pending = execution_result_pending_state(original)
            job.pending_execution = (
                {
                    key: str(original[key])
                    for key in ("execution_state", "run_id", "agent_run_id", "task_id")
                }
                if pending
                else {}
            )
            if pending:
                job.next_run_at = None
        result.append(
            {
                **job.to_dict(),
                **registration,
                "registration_required": registered is not True
                and (original is None or restricted)
                and job.enabled,
                "registration_enabled": registered
                if registered is not None
                else original is not None,
                **({"result": original} if original is not None else {}),
            }
        )
        if registered:
            try:
                incident = scoped_status(job, runtime_context, repository, include_history=True)
            except BOUNDARY_ERRORS:
                incident = {"status": "unknown"}
            if incident:
                result[-1]["admission_observation"] = incident
    return result


def set_employee_cron_registration(
    job_id: str,
    *,
    enabled: bool,
    runtime_context: dict[str, Any],
    window: dict | None = None,
    notify_on_execution_failure: bool | None = None,
    notify_on_result_ready: bool | None = None,
    monthly_rule: str | None = None,
    schedule_rule: str | None = None,
) -> dict[str, Any]:
    """Explicitly enroll or revoke an owner's schedule without running it."""
    from app.application.agent_orchestrator.run_repository import get_agent_run_repository
    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
    from app.application.agent_orchestrator.unified_task import UnifiedTaskConflictError
    from app.application.employee_runtime.scheduler_canonical import set_registration
    from app.domain.employee.registration_window import InvalidRegistrationWindow

    with _lock:
        _ensure_jobs_locked()
        job = _jobs.get(job_id)
        if job is None:
            return {"success": False, "error_code": "unknown_employee_cron_job"}
        if enabled and monthly_rule != job.monthly_rule:
            return {
                "success": False,
                "error_code": "employee_cron_rule_changed",
                "message": "定时规则已变化，请刷新并确认最新日期和时刻",
            }
        if enabled and (
            (schedule_rule is not None and schedule_rule != job.schedule_rule)
            or (job.timezone_explicit and schedule_rule is None)
        ):
            return {
                "success": False,
                "error_code": "employee_cron_rule_changed",
                "message": "定时规则已变化，请刷新并确认最新日期、时刻和时区",
            }
        repository = get_agent_run_repository()
    if not isinstance(repository, SQLAlchemyAgentRunRepository):
        return {"success": False, "error_code": "employee_cron_storage_required"}
    try:
        set_registration(
            job,
            runtime_context,
            enabled=enabled,
            repository=repository,
            window=window,
            notify_on_execution_failure=notify_on_execution_failure,
            notify_on_result_ready=notify_on_result_ready,
        )
    except UnifiedTaskConflictError:
        logger.warning("employee cron registration refused job_id=%s", job_id, exc_info=True)
        return {
            "success": False,
            "error_code": "employee_cron_scope_conflict",
            "message": "当前授权无法变更此定时登记",
        }
    except InvalidRegistrationWindow:
        return {
            "success": False,
            "error_code": "invalid_cron_window",
            "message": "有效期须为含时区的起止时间，结束须晚于开始",
        }
    return {"success": True, "job_id": job_id, "registration_enabled": enabled}


def get_employee_scheduler_status() -> dict[str, Any]:
    with _lock:
        _ensure_jobs_locked()
        return {
            "enabled": _auto_cron_enabled() and any(job.enabled for job in _jobs.values()),
            "running": bool(
                _started and _thread and _thread.is_alive() and not _stop_event.is_set()
            ),
            "stopping": bool(_thread and _thread.is_alive() and _stop_event.is_set()),
            "last_error": _last_error,
            "jobs": [job.to_dict() for job in sorted(_jobs.values(), key=lambda item: item.job_id)],
        }


# ---------------------------------------------------------------------------
# 调度循环
# ---------------------------------------------------------------------------


def _job_next_due(job: EmployeeCronJob) -> datetime | None:
    """Return the retry deadline or original scheduled slot."""
    if job.pending_execution:
        return None
    # Retry admission of the frozen slot after backoff, never advance its identity.
    return job.next_retry_at or job.next_run_at


def _seconds_until_next_due() -> float:
    with _lock:
        # A disabled scheduler retains its configured slots but stays idle.
        if not _auto_cron_enabled():
            return 60.0
        _ensure_jobs_locked()
        due_times: list[datetime] = []
        for job in _jobs.values():
            if not job.enabled or job.running:
                continue
            nxt = _job_next_due(job)
            if nxt is not None:
                due_times.append(nxt.astimezone(UTC))
    if not due_times:
        return 60.0
    now = datetime.now(UTC)
    return max(1.0, min(60.0, (min(due_times) - now).total_seconds()))


def _due_job_ids() -> list[str]:
    with _lock:
        if not _auto_cron_enabled():
            return []
        _ensure_jobs_locked()
        now = datetime.now(UTC)
        due: list[str] = []
        for job in _jobs.values():
            if not job.enabled or job.running:
                continue
            nxt = _job_next_due(job)
            if nxt is not None and nxt.astimezone(UTC) <= now:
                due.append(job.job_id)
        return due


def _scheduler_loop() -> None:
    from app.application.agent_orchestrator.run_repository import get_agent_run_repository
    from app.application.employee_runtime.scheduler_canonical import discover_due_candidates

    global _last_error
    logger.info("employee scheduler loop started")
    while not _stop_event.is_set():
        try:
            if _stop_event.wait(_seconds_until_next_due()):
                break
            due = _due_job_ids()
        except RECOVERABLE_ERRORS as exc:
            _last_error = f"scheduler discovery unavailable: {type(exc).__name__}"
            logger.exception("employee scheduler tick unavailable")
            if _stop_event.wait(30):
                break
            continue
        candidates = {}
        if len(due) > 1:
            try:
                candidates = discover_due_candidates(due, get_agent_run_repository())
            except RECOVERABLE_ERRORS:
                logger.warning(
                    "batch cron discovery unavailable; retrying individual jobs", exc_info=True
                )
        for job_id in due:
            if _stop_event.is_set():
                break
            try:
                if job_id in candidates:
                    run_employee_cron_job(
                        job_id, source="cron", _discovery_candidates=candidates[job_id]
                    )
                else:
                    run_employee_cron_job(job_id, source="cron")
            except RECOVERABLE_ERRORS as exc:
                _last_error = f"employee cron admission unavailable: {type(exc).__name__}"
                with _lock:
                    current = _jobs.get(job_id)
                    if current is not None and current.enabled:
                        current.next_retry_at = datetime.now(UTC) + timedelta(seconds=60)
                logger.warning("employee cron job failed job_id=%s: %s", job_id, exc)
    logger.info("employee scheduler loop stopped")


def start_employee_scheduler() -> dict[str, Any]:
    global _started, _thread, _last_error
    # 桌面默认关掉 cron 风暴（可用 XCAGI_EMPLOYEE_SCHEDULER=1 显式打开）
    import os

    flag = (os.environ.get("XCAGI_EMPLOYEE_SCHEDULER") or "").strip().lower()
    desktop = (os.environ.get("XCAGI_DESKTOP_MODE") or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    if flag in {"0", "false", "no", "off"} or (desktop and flag not in {"1", "true", "yes", "on"}):
        logger.info("employee scheduler skipped (desktop or XCAGI_EMPLOYEE_SCHEDULER off)")
        return {**stop_employee_scheduler(), "skipped": True}
    with _lock:
        _ensure_jobs_locked()
        if _thread and _thread.is_alive():
            # A timed-out stop cannot be turned into a successful start.
            _started = not _stop_event.is_set()
            return get_employee_scheduler_status()
        if not _auto_cron_enabled() or not any(job.enabled for job in _jobs.values()):
            _started = False
            return get_employee_scheduler_status()
        for job in _jobs.values():
            _restore_today_due_slot(job, datetime.now(ZoneInfo(job.timezone or "UTC")))
        _last_error = ""
        _stop_event.clear()
        _thread = threading.Thread(
            target=_scheduler_loop,
            name="employee-runtime-scheduler",
            daemon=True,
        )
        _started = True
        _thread.start()
    return get_employee_scheduler_status()


def stop_employee_scheduler(timeout: float = 3.0) -> dict[str, Any]:
    global _started
    thread: threading.Thread | None
    with _lock:
        thread = _thread
        _started = False
        _stop_event.set()
    if thread and thread.is_alive():
        thread.join(timeout=timeout)
    return get_employee_scheduler_status()


# ---------------------------------------------------------------------------
# 告警钩子
# ---------------------------------------------------------------------------


def set_alert_hook(hook: AlertHook | None) -> None:
    """注册失败告警回调。传入 None 清除钩子。

    回调签名：(job_id, error_message, job_dict) -> None
    回调抛出的异常会被捕获并记录，不影响调度循环。
    """
    global _alert_hook
    with _lock:
        _alert_hook = hook


def _invoke_alert_hook(job_id: str, error: str, job_dict: dict[str, Any]) -> None:
    hook = _alert_hook
    if hook is None:
        return
    try:
        hook(job_id, error, job_dict)
    except BOUNDARY_ERRORS as exc:
        logger.warning("employee cron alert hook failed job_id=%s: %s", job_id, exc)


__all__ = [
    "AlertHook",
    "get_employee_cron_jobs",
    "get_employee_scheduler_status",
    "refresh_employee_scheduler_jobs",
    "run_employee_cron_job",
    "set_alert_hook",
    "start_employee_scheduler",
    "stop_employee_scheduler",
]
