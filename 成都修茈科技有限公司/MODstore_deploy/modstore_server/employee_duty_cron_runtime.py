# mypy: disable-error-code="union-attr"
"""Tracked execution boundary for one scheduled employee duty."""

from __future__ import annotations

import importlib
from typing import Any

from modstore_server.operational_errors import RECOVERABLE_ERRORS

_SAFE_FAILURE_KINDS = frozenset({"quota", "transient", "prompt"})


def _result_failure_kind(result: dict[str, Any]) -> str:
    """Classify a failed result without returning its potentially sensitive error."""

    declared = str(result.get("failure_kind") or "").strip().lower()

    candidates: list[object] = [result.get("error")]
    nested = result.get("result") if isinstance(result.get("result"), dict) else {}
    for output in nested.get("outputs") or []:
        if not isinstance(output, dict):
            continue
        candidates.append(output.get("error"))
        detail = output.get("output") if isinstance(output.get("output"), dict) else {}
        candidates.append(detail.get("error"))

    from modstore_server.llm_failure_classifier import classify_failure_kind

    kinds = {declared} if declared in _SAFE_FAILURE_KINDS else set()
    for candidate in candidates:
        text = str(candidate or "").strip()
        if text:
            kind = classify_failure_kind(text)
            if kind in _SAFE_FAILURE_KINDS:
                kinds.add(kind)
    # One execution can contain a failed primary provider and a failed fallback.
    # Preserve the strongest operational cause instead of trusting the first
    # nested message (for example: invalid primary model + exhausted fallback).
    for kind in ("quota", "transient", "prompt"):
        if kind in kinds:
            return kind
    return ""


def _unsuccessful_code(result: dict[str, Any], status: str) -> str:
    if result.get("blocked_by_risk_gate") or status == "blocked_by_risk_gate":
        return "blocked_by_risk_gate"
    if result.get("handler_failed") or status == "handler_failed":
        outcome = "handler_failed"
    elif result.get("ok") is False or status == "failed":
        outcome = "execution_failed"
    else:
        outcome = status or "execution_failed"
    kind = _result_failure_kind(result)
    return f"{outcome}:{kind}" if kind in _SAFE_FAILURE_KINDS else outcome


def _execution_exception_code(exc: Exception) -> str:
    from modstore_server.llm_failure_classifier import classify_failure_kind

    kind = classify_failure_kind(str(exc)) or "unknown"
    return f"employee_cron_execution_exception:{kind}"


def _require_success(result: Any) -> dict[str, Any]:
    if not isinstance(result, dict):
        raise RuntimeError("employee_cron_invalid_result")
    status = str(result.get("status") or "").strip().lower()
    if (
        result.get("ok") is False
        or result.get("handler_failed")
        or result.get("blocked_by_risk_gate")
        or status in {"failed", "handler_failed", "blocked_by_risk_gate"}
    ):
        raise RuntimeError(f"employee_cron_unsuccessful:{_unsuccessful_code(result, status)}")
    return result


def _management_cron_handoff(
    employee_id: str, contract: dict[str, Any], task_brief: str
) -> dict[str, Any] | None:
    from datetime import datetime, timedelta

    from apscheduler.triggers.cron import CronTrigger
    from modstore_server.duty_roster import MANAGEMENT_SKILL_OWNERS
    from modstore_server.services.employee import (
        ManagementDispatchRequired,
        require_store_execution_id,
    )

    try:
        require_store_execution_id(employee_id)
    except ManagementDispatchRequired as exc:
        detail = dict(exc.detail)
    else:
        return None
    owner = detail["employee_id"]
    skill = str(
        contract.get("management_skill_id") or detail.get("management_skill_id") or ""
    )
    if skill and MANAGEMENT_SKILL_OWNERS.get(skill) != owner:
        raise ValueError("管理技能与正式员工不匹配")
    if skill:
        detail["management_skill_id"] = skill
    trigger_data = contract.get("trigger") or {}
    expression = str(trigger_data.get("cron") or "").strip()
    if not expression:
        from modstore_server.duty_workforce_contracts import workforce_assignments

        expression = next(
            (
                str((row.get("trigger") or {}).get("cron") or "")
                for row in workforce_assignments()
                if row.get("employee_id") == owner
                and str(row.get("management_skill_id") or "") == skill
            ),
            "",
        )
    if not expression:
        raise ValueError("管理岗位缺少已登记的定时合同")
    from zoneinfo import ZoneInfo

    from modstore_server.duty_workforce_contracts import load_workforce_contracts

    from modstore_server.services.employee import handoff_digest

    timezone_name = str(contract.get("timezone") or load_workforce_contracts()["timezone"])
    trigger = CronTrigger.from_crontab(expression, timezone=ZoneInfo(timezone_name))
    now = datetime.now(trigger.timezone)
    # Find the latest scheduled occurrence, including a delayed scheduler wakeup.
    lookback = timedelta(minutes=1)
    while True:
        candidate = trigger.get_next_fire_time(None, now - lookback)
        if candidate is not None and candidate <= now:
            break
        if lookback >= timedelta(days=366 * 8):
            raise ValueError("定时合同没有已到期的时段")
        lookback *= 2
    while (
        following := trigger.get_next_fire_time(candidate, now)
    ) and following <= now:
        candidate = following
    return {
        **detail,
        "ok": False,
        "status": "awaiting_host",
        "task_id": f"cron-{owner}-{skill or 'duty'}-{int(candidate.timestamp())}",
        "scheduled_for": candidate.isoformat(),
        "cron": expression,
        "timezone": str(trigger.timezone),
        "contract_sha256": handoff_digest({k: v for k, v in contract.items() if k != "skills"}),
        "task_brief_sha256": handoff_digest(task_brief),
        "requires_approval": contract.get("risk_level") not in {"low", "medium"},
    }


def execute_employee_cron_duty(
    *,
    employee_id: str,
    task_brief: str,
    work_contract: dict[str, Any],
    schedule_source: str,
    project_root: str,
) -> dict[str, Any]:
    """Execute reviewed low/medium duty and write a success/failure runtime receipt."""

    import json

    from modstore_server.scheduler_runtime import DeferredJobRun, track_job_run
    from modstore_server.services.llm import resolve_platform_bench_llm

    handoff = _management_cron_handoff(employee_id, work_contract, task_brief)
    if handoff is not None:
        job_id = f"employee_cron:{handoff['employee_id']}"
        if skill := handoff.get("management_skill_id"):
            job_id += f":{skill}"
        with track_job_run(job_id):
            raise DeferredJobRun(json.dumps(handoff, ensure_ascii=False))
        return handoff
    employee_executor = importlib.import_module("modstore_server.employee_executor")
    risk_level = str(work_contract.get("risk_level") or "medium").strip().lower()
    bench_provider, bench_model = resolve_platform_bench_llm()
    with track_job_run(f"employee_cron:{employee_id}"):
        input_data = {
            "trigger": "schedule",
            "schedule_source": schedule_source,
            "work_contract": {
                "schema": "xcagi.duty_employee_work_contracts/v1",
                "mode": str(work_contract.get("mode") or "execute"),
                "risk_level": risk_level,
                "acceptance": list(work_contract.get("acceptance") or []),
            },
            # The reviewed contract approves only low/medium unattended
            # duty. High-risk actions retain the existing approval/veto.
            "allow_medium_risk": risk_level in {"low", "medium"},
            "non_blocking_human_questions": True,
            "allow_high_risk_real_run": False,
            **({"project_root": project_root} if project_root else {}),
        }
        from modstore_server.employee_duty_input_resolver import (
            resolve_employee_duty_input,
        )

        try:
            resolved_input = resolve_employee_duty_input(employee_id)
        except RECOVERABLE_ERRORS as exc:
            raise RuntimeError("employee_cron_input_resolution_failed") from exc
        if resolved_input is not None:
            input_data.update(dict(resolved_input.get("input_data") or {}))
        try:
            execution = employee_executor.execute_employee_task(
                employee_id,
                task_brief,
                input_data,
                user_id=0,
                # Scheduled duty is a platform expense, independent of stale
                # provider/model names in an old employee manifest.
                bench_llm_override=(
                    (bench_provider, bench_model) if bench_provider and bench_model else None
                ),
            )
        except RECOVERABLE_ERRORS as exc:
            raise RuntimeError(_execution_exception_code(exc)) from exc
        result = _require_success(execution)
        if resolved_input is not None:
            result["duty_input_receipt"] = dict(resolved_input.get("receipt") or {})
        return result


__all__ = ["execute_employee_cron_duty"]
