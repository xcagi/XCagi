"""Bounded diagnostics and recovery choices for an existing host call."""

import re
from typing import Any

from xcagi_core import receipt_recovery_choices

from app.domain.task_lifecycle.results import (
    execution_result_outcome_unknown,
    execution_result_proven_not_executed,
)
from app.domain.task_lifecycle.runtime_read_failures import _declined_read, read_diagnostic
from app.domain.task_lifecycle.runtime_receipts import receipt_state, receipt_verified


def failure_classification(kind: object) -> dict[str, str]:
    if isinstance(kind, str) and kind in {"transient", "permission", "permanent", "programming"}:
        return {"failure_kind": kind}
    return {}


def _empty_or_failed_projection(child: Any) -> bool:
    # SQL publishes a terminal summary even when dispatch never reached a tool.
    output = child.final_output
    if not output:
        return True
    match output:
        case dict({"business_result": dict({
            "status": "failed", "success": False,
            "evidence": dict({"completed_tool_count": 0, "pending_approval": False}),
        }) as summary}) if len(output) == 1:
            return bool(summary.get("run_id") == child.run_id)
    return False


def worker_failure(child: Any, call: dict[str, Any]) -> dict[str, str]:
    """Only a matching terminal event can attest to where dispatch stopped."""
    code = "worker_execution_failed"
    if child.error != code or not child.events or child.run_id != call.get("child_run_id"):
        return {}
    # SQL appends run.state_changed after the worker event, including on reload.
    failure_id = child.metadata.get("worker_failure_event_id")
    if not failure_id:
        return {}
    event = next((e for e in reversed(child.events) if e.event_type == "task.worker_failed"), None)
    if (
        event is None or event.event_id != failure_id or event.run_id != child.run_id
        or not isinstance(event.data, dict)
        or event.data.get("error_code") != code
    ):
        return {}
    kind = failure_classification(event.data.get("failure_kind"))
    if not kind:
        return {}
    if child.status == "blocked" and event.data.get("execution_state") == "unknown":
        stage = "execution_unknown"
    elif (
        child.status == "failed"
        and event.data.get("execution_state") == "failed"
        and call.get("read_only") is True
        and not child.tool_calls
        and child.steps
        and not child.artifacts
        and _empty_or_failed_projection(child)
        and all(
            step.status == "pending" and not (step.started_at or step.attempt_count or step.output)
            for step in child.steps
        )
    ):
        stage = "dispatch"
    else:
        return {}
    return {"error_code": code, "failure_stage": stage, **kind}


def bound_tool_diagnostic(call: dict, step: dict) -> dict[str, str]:
    """Only machine codes from the matching action may enter first-fault metadata."""
    output = step.get("output")
    if (step.get("status") != "failed" or not isinstance(output, dict) or output.get("success") is not False
            or any(call.get(k) != step.get(k) for k in ("tool_id", "action", "params"))):
        return {}
    code, stage, metadata = output.get("error_code"), output.get("stage"), step.get("metadata")
    if (
        not isinstance(metadata, dict) or code != metadata.get("error_code")
        or not isinstance(code, str) or len(code) > 80 or not re.fullmatch(r"[a-z][a-z0-9]*(?:_[a-z][a-z0-9]*)+", code)
        or not isinstance(stage, str) or stage != call.get("action") or not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", stage)
    ):
        return {}
    return {"error_code": code, "failure_stage": stage}


def recovery_choices(call: dict[str, Any]) -> dict[str, Any]:
    receipt = call.get("receipt") or {}
    state = receipt_state(call)
    records = receipt.get("tool_calls") or []
    latest = records[-1] if records and isinstance(records[-1], dict) else {}
    details = latest["metadata"] if isinstance(latest.get("metadata"), dict) else {}
    stage = receipt.get("failure_stage")
    diagnostic: dict[str, Any] = bound_tool_diagnostic(call, latest) if state in ("blocked", "failed") else {}
    read_only = call.get("read_only") is True
    output = latest.get("output") or {}
    # The child stays blocked. Only the original host's explicit, bound
    # pre-dispatch rejection can invite a new, separately authorized read.
    correctable = (
        not stage and read_only and bool(diagnostic) and output.get("parameter_correction") is True
        and output.get("retryable") is False and not output.get("http_status") and _declined_read(call)
        and not execution_result_outcome_unknown(output, include_execution=True)
    )
    disposition, actions = receipt_recovery_choices(
        output["execution_status"] if correctable else state, receipt_verified(call), receipt, read_only,
        execution_result_proven_not_executed,
    )
    if correctable:
        diagnostic["parameter_correction"] = True
    if stage in ("dispatch", "execution_unknown", "receipt_readback"):
        diagnostic = {"failure_stage": stage, **failure_classification(receipt.get("failure_kind"))}
    if read_only and (detail := read_diagnostic(call)):
        diagnostic["read_diagnostic"] = detail
    return {
        **diagnostic,
        "result_state": state,
        "disposition": disposition,
        "reason": str(receipt.get("message") or latest.get("error") or "")[:1000],
        "error_code": str(details.get("error_code") or receipt.get("error_code") or "")[:128],
        "error_type": str(details.get("error_type") or "")[:128],
        "allowed_actions": actions,
        "replay_original_call": False,
        "preserve_completed_steps": True,
        "authority_recheck_required": True,
    }
