"""运行时状态读取端点：一处回答「什么在跑 / 什么停了 / 各 job 上次成功何时」。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from modstore_server.employee_cron_registration_ledger import (
    DEFERRED_STATUS,
    REGISTRATION_PREFIX,
    RETIRED_STATUS,
)
from modstore_server.operational_errors import RECOVERABLE_ERRORS
from modstore_server.scheduler_runtime import get_runtime_status

router = APIRouter(tags=["scheduler-runtime"])

_EXECUTION_PREFIX = "employee_cron:"


@router.get("/api/scheduler/runtime")
def scheduler_runtime(stale_after_seconds: int | None = None) -> dict:
    """按 job 汇总的调度器运行时真相；``stale_after_seconds`` 可覆盖停摆阈值。"""
    runtime = get_runtime_status(stale_after_seconds=stale_after_seconds)
    jobs = runtime.get("jobs") or []
    registrations = {
        str(item.get("job_id") or "").removeprefix(REGISTRATION_PREFIX): item
        for item in jobs
        if str(item.get("job_id") or "").startswith(REGISTRATION_PREFIX)
    }
    registered_ids = {
        employee_id
        for employee_id, item in registrations.items()
        if str(item.get("last_status") or "") == "success"
    }
    registration_failing = {
        employee_id
        for employee_id, item in registrations.items()
        if str(item.get("last_status") or "") == "failed"
    }
    approval_required = {
        employee_id
        for employee_id, item in registrations.items()
        if str(item.get("last_status") or "") == DEFERRED_STATUS
    }
    # Registration uses owner.skill, while management handoffs use owner:skill.
    # Relate a receipt only to its exact registration. Keep original job IDs in
    # the ledger and use append order when both historical spellings exist.
    receipt_assignments = {
        assignment.replace(".", ":", 1): assignment for assignment in registrations
    }
    observed: dict[str, dict] = {}
    for item in jobs:
        job_id = str(item.get("job_id") or "")
        if not job_id.startswith(_EXECUTION_PREFIX):
            continue
        receipt = job_id.removeprefix(_EXECUTION_PREFIX)
        assignment = (
            receipt if receipt in registrations else receipt_assignments.get(receipt, receipt)
        )
        previous = observed.get(assignment)
        if previous is None or item["last_run_id"] > previous["last_run_id"]:
            observed[assignment] = item
    from modstore_server.duty_roster import is_retired_duty_employee_id

    retired = set()
    conflicts = set()
    for assignment, registration in registrations.items():
        owner = assignment.split(".", 1)[0].split(":", 1)[0]
        declared_retired = is_retired_duty_employee_id(owner)
        if registration.get("last_status") == RETIRED_STATUS:
            execution = observed.get(assignment)
            retired_id = registration.get("last_run_id")
            observed_id = execution.get("last_run_id") if execution else None
            if declared_retired and (
                execution is None
                or (
                    type(retired_id) is int
                    and type(observed_id) is int
                    and observed_id < retired_id
                )
            ):
                retired.add(assignment)
            else:
                conflicts.add(assignment)
        elif declared_retired and assignment in registered_ids | approval_required:
            conflicts.add(assignment)
    # A new execution invalidates an older retirement receipt. Keep original
    # ledger status/state available while making the registration conflict actionable.
    jobs = [
        (
            {
                **item,
                "observed_state": item.get("state"),
                "state": "failing",
                "diagnostic_error_code": "employee_cron_retired:unexpected_activity",
                "diagnostic_reason": "退役岗位仍有活跃注册或注销后的执行回执",
            }
            if str(item.get("job_id") or "").removeprefix(REGISTRATION_PREFIX) in conflicts
            and str(item.get("job_id") or "").startswith(REGISTRATION_PREFIX)
            else item
        )
        for item in jobs
    ]
    registration_failing.update(conflicts)

    observed_registered = registered_ids.intersection(observed)
    failing = {
        employee_id
        for employee_id in observed_registered
        if str(observed[employee_id].get("last_status") or "") == "failed"
    }
    stale = {
        employee_id
        for employee_id in observed_registered
        if str(observed[employee_id].get("state") or "") == "stale"
    }
    successful = {
        employee_id
        for employee_id in observed_registered
        if observed[employee_id].get("last_status") == "success"
    }
    deferred = {
        employee_id
        for employee_id in observed_registered
        if observed[employee_id].get("last_status") == DEFERRED_STATUS
    }
    failure_code_counts: dict[str, int] = {}
    for employee_id in failing:
        code = str(observed[employee_id].get("last_error_code") or "").strip()
        if code:
            failure_code_counts[code] = failure_code_counts.get(code, 0) + 1
    deferred_observed = (approval_required - conflicts).intersection(observed)
    # Raw rows remain available, including older failures. Current action is
    # based on the latest receipt for each assignment and its approval policy.
    actionable_jobs = [
        item
        for item in jobs
        if not str(item.get("job_id") or "").startswith(_EXECUTION_PREFIX)
        and not (
            str(item.get("job_id") or "").startswith(REGISTRATION_PREFIX)
            and str(item["job_id"]).removeprefix(REGISTRATION_PREFIX) in retired
        )
    ] + [
        item
        for assignment, item in observed.items()
        if assignment not in approval_required - conflicts and assignment not in retired
    ]
    # Publish the same selection used for the counters. Consumers can still
    # inspect every original receipt without rebuilding the assignment join.
    scopes = {item["job_id"]: "current" for item in actionable_jobs}
    scopes.update({observed[key]["job_id"]: "policy_held" for key in deferred_observed})
    scopes.update({f"{REGISTRATION_PREFIX}{key}": "retired" for key in retired})
    scopes.update({observed[key]["job_id"]: "retired" for key in retired.intersection(observed)})
    runtime["jobs"] = [
        {**item, "diagnostic_scope": scopes.get(item["job_id"], "historical")} for item in jobs
    ]

    def _actionable_count(state: str) -> int:
        return sum(item.get("state") == state for item in actionable_jobs)

    held_failures = sum(observed[key].get("state") == "failing" for key in deferred_observed)
    held_stale = sum(observed[key].get("state") == "stale" for key in deferred_observed)

    summary_value = runtime.get("summary")
    summary: dict[str, Any] = summary_value if isinstance(summary_value, dict) else {}
    runtime["summary"] = summary
    summary["policy_held_failures"] = held_failures
    summary["policy_held_stale"] = held_stale
    summary["actionable_failing"] = _actionable_count("failing")
    summary["actionable_stale"] = _actionable_count("stale")
    summary["actionable_never_run"] = len(registered_ids - observed_registered)

    runtime["employee_duty"] = {
        "registration_observable": bool(registrations),
        "registered_cron_count": len(registered_ids),
        "registration_failing_count": len(registration_failing),
        "retired_registration_count": len(retired),
        "retirement_conflict_count": len(conflicts),
        "approval_required_count": len(approval_required),
        "observed_cron_count": len(observed_registered),
        "last_success_count": len(successful),
        "deferred_count": len(deferred),
        "failing_count": len(failing),
        "failure_code_counts": dict(sorted(failure_code_counts.items())),
        "never_run_count": len(registered_ids - observed_registered),
        "approval_required_observed_execution_count": len(deferred_observed),
        "policy_held_observed_failure_count": held_failures,
        "policy_held_observed_stale_count": held_stale,
        "unregistered_observed_count": len(
            set(observed) - registered_ids - approval_required - retired
        ),
    }
    runtime["employee_duty_details"] = {
        "registered_employee_ids": sorted(registered_ids),
        "retired_employee_ids": sorted(retired),
        "retirement_conflict_employee_ids": sorted(conflicts),
        "registration_failing_employee_ids": sorted(registration_failing),
        "approval_required_employee_ids": sorted(approval_required),
        "observed_employee_ids": sorted(observed_registered),
        "successful_employee_ids": sorted(successful - stale),
        "deferred_employee_ids": sorted(deferred),
        "failing_employee_ids": sorted(failing),
        "stale_employee_ids": sorted(stale),
        "never_run_employee_ids": sorted(registered_ids - observed_registered),
        "unregistered_observed_employee_ids": sorted(
            set(observed) - registered_ids - approval_required - retired
        ),
    }
    try:
        from modstore_server.storage_pressure_self_heal import (
            get_storage_pressure_status,
        )

        runtime["storage_pressure"] = get_storage_pressure_status(limit=20)
    except RECOVERABLE_ERRORS as exc:  # pragma: no cover - observability must remain failure-safe.
        runtime["storage_pressure"] = {
            "ok": False,
            "reason": "storage_pressure_status_unavailable",
            "error": type(exc).__name__,
        }
    runtime["ok"] = bool(runtime.get("ok")) and all(
        (
            int(summary.get("actionable_failing") or 0) == 0,
            int(summary.get("actionable_stale") or 0) == 0,
            int(summary.get("actionable_never_run") or 0) == 0,
            bool((runtime.get("storage_pressure") or {}).get("ok")),
        )
    )
    runtime["status"] = "healthy" if runtime["ok"] else "degraded"
    return runtime
