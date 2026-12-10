"""Persistent pending-approval ledger and audited resume/reject state machine."""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, cast

from app.domain.autonomy.audit_log import append_autonomy_audit
from app.domain.autonomy.autonomy_guard import RiskDecision, evaluate_risk
from app.utils.operational_errors import BOUNDARY_ERRORS
from app.utils.process_lock import exclusive_file_lock

_FHD_ROOT = Path(__file__).resolve().parents[3]
_DEFAULT_LEDGER_PATH = _FHD_ROOT / "metrics" / "autonomy-approval-ledger.jsonl"
_LOCK = threading.RLock()
UTC = timezone.utc  # noqa: UP017 - shared module must import on Python 3.10
_EXECUTORS: dict[str, Callable[[dict[str, Any]], Any]] = {}
_ACTION_EXECUTORS: dict[str, Callable[[dict[str, Any]], Any]] = {}
_TERMINAL_STATES = frozenset({"executed", "rejected", "execution_failed", "superseded"})
_AWAITING_REVIEW_STATES = frozenset({"pending_approval", "approval_requested"})
_SENSITIVE_KEYS = frozenset({"token", "secret", "password", "authorization", "api_key"})


class ApprovalStateError(RuntimeError):
    pass


class ExecutionNotDispatchableError(ApprovalStateError):
    """The approval exists, but this control plane cannot execute it safely."""


def _ledger_path() -> Path:
    raw = (os.environ.get("XCAGI_AUTONOMY_APPROVAL_LEDGER_PATH") or "").strip()
    if raw:
        return Path(raw).expanduser()
    data_root = (os.environ.get("XCAGI_AUTONOMY_DATA_DIR") or "").strip()
    if data_root:
        return Path(data_root).expanduser() / _DEFAULT_LEDGER_PATH.name
    xcagi_root = (os.environ.get("XCAGI_DATA_DIR") or "").strip()
    if xcagi_root:
        return Path(xcagi_root).expanduser() / "autonomy" / _DEFAULT_LEDGER_PATH.name
    return _DEFAULT_LEDGER_PATH


@contextmanager
def _ledger_transaction() -> Iterator[None]:
    """Serialize ledger transitions across threads/workers, never remote execution."""
    path = _ledger_path()
    # A separate stable lock survives append opens; the shared primitive is reentrant.
    with _LOCK:
        try:
            with exclusive_file_lock(
                path.with_name(path.name + ".lock"),
                blocking=True,
                timeout=10,
                reject_symlink=True,
            ):
                yield
        except OSError as exc:
            raise ApprovalStateError(
                "approval ledger unavailable; retry after checking state"
            ) from exc


def _iso_now() -> str:
    return datetime.now(UTC).isoformat()


def _safe_payload(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): "[REDACTED]"
            if any(mark in str(key).lower() for mark in _SENSITIVE_KEYS)
            else _safe_payload(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_safe_payload(item) for item in value]
    if isinstance(value, tuple):
        return [_safe_payload(item) for item in value]
    if isinstance(value, str | int | float | bool) or value is None:
        return value
    return str(value)


def _append_ledger(record: dict[str, Any]) -> dict[str, Any]:
    row = {**record, "timestamp": str(record.get("timestamp") or _iso_now())}
    path = _ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with _ledger_transaction(), path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
    return row


def _read_ledger() -> list[dict[str, Any]]:
    path = _ledger_path()
    if not path.is_file():
        return []
    result: list[dict[str, Any]] = []
    with _ledger_transaction(), path.open("r", encoding="utf-8") as stream:
        for line in stream:
            try:
                item = json.loads(line)
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            if isinstance(item, dict):
                result.append(item)
    return result


def _latest(action_id: str) -> dict[str, Any] | None:
    for item in reversed(_read_ledger()):
        if str(item.get("action_id") or "") == str(action_id):
            return cast("dict[str, Any]", item)
    return None


def get_action_state(action_id: str) -> dict[str, Any] | None:
    latest = _latest(action_id)
    return dict(latest) if latest is not None else None


def register_action_executor(
    name: str,
    executor: Callable[[dict[str, Any]], Any],
    *,
    action_id: str | None = None,
) -> None:
    if action_id:
        _ACTION_EXECUTORS[str(action_id)] = executor
    else:
        _EXECUTORS[str(name)] = executor


@_ledger_transaction()
def record_pending_action(
    *,
    action: str,
    action_id: str,
    payload: dict[str, Any] | None,
    decision: RiskDecision,
    source: str,
    executor_name: str = "",
    executor: Callable[[dict[str, Any]], Any] | None = None,
    retry_failed: bool = False,
    retry_approval_id: str = "",
) -> dict[str, Any]:
    if not decision.requires_confirmation or decision.allowed:
        raise ApprovalStateError("only a pending RiskDecision can enter pending_approval")
    existing = _latest(action_id)
    retry = {}
    if retry_failed:
        previous_ids = (existing or {}).get("previous_approval_ids", [])
        if (
            action != "apply_release_to_cvm"
            or not re.fullmatch(r"release:[0-9a-f]{40}", action_id)
            or not re.fullmatch(r"[1-9][0-9]*", retry_approval_id)
            or not existing
        ):
            raise ApprovalStateError(
                "retry requires a failed exact release and a fresh workflow run"
            )
        if (
            existing.get("retry_approval_id") == retry_approval_id
            and existing.get("state") in _AWAITING_REVIEW_STATES
        ):
            return existing
        if existing.get("state") != "execution_failed" or retry_approval_id in [
            existing.get("approval_id"),
            *previous_ids,
        ]:
            raise ApprovalStateError(
                "only an execution_failed release can request another approval"
            )
        retry = {
            "retry_approval_id": retry_approval_id,
            "previous_approval_ids": [*previous_ids, existing.get("approval_id", "")],
            "retry_of_failed_at": existing.get("execution_failed_at"),
        }
    if existing and str(existing.get("action") or "") != action:
        raise ApprovalStateError(
            f"action_id {action_id} already belongs to {existing.get('action')}"
        )
    if existing and str(existing.get("state") or "") in _AWAITING_REVIEW_STATES:
        return existing
    if existing and str(existing.get("state") or "") in _TERMINAL_STATES and not retry:
        # Idempotent scheduler retries must not resurrect rejected/finished work.
        return existing
    if existing and str(existing.get("state") or "") == "approved":
        # A deferred executor owns this action now. Scheduler retries must not
        # turn it back into a pending approval.
        return existing
    if executor is not None:
        register_action_executor(action, executor, action_id=action_id)
    row = _append_ledger(
        {
            "action_id": action_id,
            "action": action,
            "state": "pending_approval",
            "source": source,
            "executor_name": executor_name,
            "payload": _safe_payload(payload or {}),
            "risk_decision": decision.to_dict(),
            **retry,
        }
    )
    append_autonomy_audit(
        {
            "action_id": action_id,
            "action": action,
            "risk_level": decision.risk_level.name,
            "decision": "pending_approval",
            "outcome": "queued",
            "event_type": "approval",
            "policy": decision.policy,
            "rollback_path": decision.rollback_path,
            "source": source,
        }
    )
    return row


def _check_retry_approval(latest: dict[str, Any], approval_id: str) -> None:
    expected = latest.get("retry_approval_id")
    if expected and approval_id != expected:
        raise ApprovalStateError("callback does not belong to the current release retry")


@_ledger_transaction()
def mark_approval_requested(
    action_id: str,
    *,
    approval_id: str,
    source: str = "github_dispatcher",
) -> dict[str, Any]:
    latest = _latest(action_id)
    if latest is None:
        raise ApprovalStateError(f"pending action not found: {action_id}")
    _check_retry_approval(latest, approval_id)
    state = str(latest.get("state") or "")
    if state == "approval_requested":
        return latest
    if state != "pending_approval":
        raise ApprovalStateError(f"action {action_id} is not pending (state={state})")
    row = _append_ledger(
        {
            **latest,
            "state": "approval_requested",
            "approval_id": str(approval_id or ""),
            "approval_requested_at": _iso_now(),
        }
    )
    risk = (latest.get("risk_decision") or {}).get("risk_level") or "BLOCKED"
    append_autonomy_audit(
        {
            "action_id": action_id,
            "action": str(latest.get("action") or ""),
            "risk_level": risk,
            "decision": "approval_requested",
            "outcome": "github_environment_requested",
            "event_type": "approval",
            "source": source,
            "metadata": {"approval_id": str(approval_id or "")},
        }
    )
    return row


def request_action(
    action: str,
    *,
    payload: dict[str, Any] | None = None,
    action_id: str | None = None,
    source: str = "runtime",
    executor_name: str = "",
    executor: Callable[[dict[str, Any]], Any] | None = None,
    retry_failed: bool = False,
    retry_approval_id: str = "",
) -> tuple[RiskDecision, dict[str, Any] | None]:
    resolved_id = str(action_id or uuid.uuid4().hex)
    decision = evaluate_risk(action, action_id=resolved_id, source=source)
    pending = None
    if decision.requires_confirmation and not decision.allowed:
        pending = record_pending_action(
            action=action,
            action_id=resolved_id,
            payload=payload,
            decision=decision,
            source=source,
            executor_name=executor_name,
            executor=executor,
            retry_failed=retry_failed,
            retry_approval_id=retry_approval_id,
        )
    return decision, pending


def _execute_self_maintenance_merge(payload: dict[str, Any]) -> dict[str, Any]:
    from modstore_server.maintenance_loop.merge import _auto_merge_low_risk_branch

    # The ledger claim records the human approval; the merge owner still applies
    # its independent evidence, risk and original branch gates.
    result = _auto_merge_low_risk_branch(
        run_id=str(payload.get("run_id") or ""),
        task_id=str(payload.get("task_id") or "") or None,
        branch=str(payload.get("branch") or "") or None,
        steps=payload.get("steps") if isinstance(payload.get("steps"), list) else None,
    )
    if not isinstance(result, dict):
        raise ApprovalStateError("maintenance merge returned an invalid execution receipt")
    return result


register_action_executor("self_maintenance_merge", _execute_self_maintenance_merge)


@_ledger_transaction()
def _claim_action(
    action_id: str,
    *,
    approver: str,
    approval_id: str = "",
    executor: Callable[[dict[str, Any]], Any] | None = None,
    defer_execution: bool = False,
) -> tuple[dict[str, Any], Callable[[dict[str, Any]], Any] | None]:
    latest = _latest(action_id)
    if latest is None:
        raise ApprovalStateError(f"pending action not found: {action_id}")
    _check_retry_approval(latest, approval_id)
    state = str(latest.get("state") or "")
    if state == "rejected":
        raise ApprovalStateError(f"action {action_id} was rejected and cannot be retried")
    if state not in _AWAITING_REVIEW_STATES:
        raise ApprovalStateError(f"action {action_id} is not pending (state={state})")
    actor = str(approver or "").strip()
    if not actor:
        raise ApprovalStateError("approver is required")
    if defer_execution and not str(approval_id or "").strip():
        raise ApprovalStateError("deferred execution requires a bound workflow approval_id")
    action = str(latest.get("action") or "")
    decision = evaluate_risk(
        action,
        {
            "human_approved": True,
            "approved_by": actor,
            "approval_id": approval_id,
            "trigger": "approval_resume",
        },
        action_id=action_id,
        source="approval_resume",
    )
    if not decision.allowed:
        raise ApprovalStateError(f"autonomy_guard still denied action: {decision.reason}")
    chosen: Callable[[dict[str, Any]], Any] | None = None
    if not defer_execution:
        chosen = executor or _ACTION_EXECUTORS.get(action_id)
        if chosen is None:
            chosen = _EXECUTORS.get(str(latest.get("executor_name") or ""))
        if chosen is None:
            raise ExecutionNotDispatchableError(
                f"approved action {action_id} has no registered executor; execution was not attempted"
            )
    approved_row = _append_ledger(
        {
            **latest,
            "state": "approved",
            "approver": actor,
            "approval_id": approval_id,
            "approved_at": _iso_now(),
        }
    )
    append_autonomy_audit(
        {
            "action_id": action_id,
            "action": action,
            "risk_level": decision.risk_level.name,
            "decision": "approved",
            "approver": actor,
            "outcome": "execution_deferred" if defer_execution else "execution_started",
            "event_type": "approval",
            "policy": decision.policy,
            "rollback_path": decision.rollback_path,
            "source": "approval_resume",
            "metadata": {"approval_id": approval_id},
        }
    )
    if not defer_execution:
        _ACTION_EXECUTORS.pop(action_id, None)
    return approved_row, chosen


def resume_action(
    action_id: str,
    *,
    approver: str,
    approval_id: str = "",
    executor: Callable[[dict[str, Any]], Any] | None = None,
    defer_execution: bool = False,
) -> dict[str, Any]:
    approved_row, chosen = _claim_action(
        action_id,
        approver=approver,
        approval_id=approval_id,
        executor=executor,
        defer_execution=defer_execution,
    )
    if defer_execution:
        return approved_row
    raw_payload = approved_row.get("payload")
    payload = raw_payload if isinstance(raw_payload, dict) else {}
    actor = approved_row["approver"]
    assert chosen is not None
    try:
        raw_outcome = chosen(
            {
                **dict(payload or {}),
                "_approval": {"approver": actor, "approval_id": approval_id},
            }
        )
    except BOUNDARY_ERRORS:
        # The executor boundary cannot know whether an exception occurred before
        # or after a remote write. Keep the original claim for reconciliation.
        logging.getLogger(__name__).exception("approved action execution outcome unknown")
        return _record_unverified_outcome(
            action_id, approval_id, {"error": "action_execution_interrupted"}
        )
    else:
        outcome = raw_outcome if isinstance(raw_outcome, dict) else {"result": raw_outcome}
        flags = [outcome[key] for key in ("ok", "success") if key in outcome]
        if (
            not flags
            or any(type(flag) is not bool or flag is not flags[0] for flag in flags)
            or outcome.get("reconciliation_required") is True
            or outcome.get("outcome") == "unknown"
        ):
            # An ambiguous receipt is not proof of either success or failure.
            # Keep the original approval claimed; a verified callback may settle
            # it, but neither the scheduler nor another approver may replay it.
            # Ledger errors must not be mistaken for a failed business execution.
            return _record_unverified_outcome(action_id, approval_id, outcome)
        ok = flags[0]
    return complete_action(
        action_id,
        success=ok,
        approver=actor,
        approval_id=approval_id,
        outcome=outcome,
    )


@_ledger_transaction()
def _record_unverified_outcome(
    action_id: str, approval_id: str, outcome: dict[str, Any]
) -> dict[str, Any]:
    latest = _latest(action_id)
    if latest is None or str(latest.get("approval_id") or "") != approval_id:
        raise ApprovalStateError("execution receipt does not belong to the approved workflow")
    if latest.get("state") != "approved":
        return latest
    row = _append_ledger(
        {
            **latest,
            "execution_status": "outcome_unknown",
            "outcome": {
                "ok": False,
                "error": "executor_outcome_unverified",
                "reconciliation_required": True,
                "receipt": _safe_payload(outcome),
            },
        }
    )
    append_autonomy_audit(
        {
            "action_id": action_id,
            "action": str(latest.get("action") or ""),
            "risk_level": (latest.get("risk_decision") or {}).get("risk_level") or "BLOCKED",
            "decision": "approved",
            "outcome": "outcome_unknown",
            "event_type": "action_outcome",
            "source": "approval_resume",
        }
    )
    return row


@_ledger_transaction()
def complete_action(
    action_id: str,
    *,
    success: bool,
    approver: str = "",
    approval_id: str = "",
    outcome: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Record the real executor result after a deferred workflow action."""

    latest = _latest(action_id)
    if latest is None:
        raise ApprovalStateError(f"approved action not found: {action_id}")
    _check_retry_approval(latest, approval_id)
    bound_approval_id = str(latest.get("approval_id") or "")
    if approval_id != bound_approval_id or (
        latest.get("executor_name") == "github_deploy" and not bound_approval_id.strip()
    ):
        raise ApprovalStateError("execution receipt does not belong to the approved workflow")
    state = str(latest.get("state") or "")
    terminal_state = "executed" if success else "execution_failed"
    if state == terminal_state:
        # The server-side deploy script and the authenticated workflow callback
        # both report the same real outcome. Treat the second report as an
        # idempotent acknowledgement instead of failing a successful workflow.
        return latest
    if state in _TERMINAL_STATES:
        raise ApprovalStateError(f"action {action_id} is already terminal (state={state})")
    if state != "approved":
        raise ApprovalStateError(f"action {action_id} is not approved (state={state})")
    actor = str(approver or latest.get("approver") or "").strip()
    if not actor:
        raise ApprovalStateError("approver is required")
    safe_outcome = _safe_payload(outcome or {})
    terminal_at_key = "executed_at" if success else "execution_failed_at"
    row = _append_ledger(
        {
            **latest,
            "state": terminal_state,
            "execution_status": terminal_state,
            "approver": actor,
            "approval_id": approval_id or str(latest.get("approval_id") or ""),
            "outcome": safe_outcome,
            terminal_at_key: _iso_now(),
        }
    )
    risk = (latest.get("risk_decision") or {}).get("risk_level") or "BLOCKED"
    append_autonomy_audit(
        {
            "action_id": action_id,
            "action": str(latest.get("action") or ""),
            "risk_level": risk,
            "decision": terminal_state,
            "approver": actor,
            "outcome": terminal_state,
            "event_type": "action_outcome",
            "source": "approval_resume",
            "metadata": {
                "approval_id": approval_id or str(latest.get("approval_id") or ""),
                "outcome": safe_outcome,
            },
        }
    )
    if success and str(latest.get("action") or "") == "apply_release_to_cvm":
        from app.application.autonomy.approval_center import (
            reconcile_obsolete_release_actions,
        )

        superseded = reconcile_obsolete_release_actions(
            reference_action_id=action_id,
            resolved_by="system:release-reconciler",
        )
        if superseded:
            row = {**row, "superseded_count": len(superseded)}
    return row


@_ledger_transaction()
def complete_automatic_action(
    action_id: str,
    *,
    success: bool,
    outcome: dict[str, Any] | None = None,
    retry_of_failed_at: str = "",
) -> dict[str, Any]:
    """Settle a release after the deployment script verifies its real result.

    This is deliberately not exposed by the approval HTTP routes. The caller is
    the server-side updater, and a rejected/cancelled release stays terminal.
    """

    latest = _latest(action_id)
    if latest is None:
        raise ApprovalStateError(f"automatic action not found: {action_id}")
    if latest.get("action") != "apply_release_to_cvm":
        raise ApprovalStateError("automatic settlement is limited to release application")
    state = str(latest.get("state") or "")
    terminal_state = "executed" if success else "execution_failed"
    if state == terminal_state:
        return latest
    # A verified retry may supersede only the matching automatic failure.
    retry = (
        state == "execution_failed"
        and success
        and latest.get("approval_mode") == "automatic"
        and bool(retry_of_failed_at)
        and latest.get("execution_failed_at") == retry_of_failed_at
    )
    if state in _TERMINAL_STATES and not retry:
        raise ApprovalStateError(f"action {action_id} is already terminal (state={state})")
    if not retry and state not in _AWAITING_REVIEW_STATES:
        raise ApprovalStateError(f"action {action_id} cannot settle in state={state}")
    if retry:
        latest["retry_of_failed_at"] = latest.pop("execution_failed_at")
    safe_outcome = _safe_payload(outcome or {})
    actor = "system:high-risk-policy"
    terminal_at_key = "executed_at" if success else "execution_failed_at"
    row = _append_ledger(
        {
            **latest,
            "state": terminal_state,
            "execution_status": terminal_state,
            "approver": actor,
            "approval_mode": "automatic",
            "outcome": safe_outcome,
            terminal_at_key: _iso_now(),
        }
    )
    risk = (latest.get("risk_decision") or {}).get("risk_level") or "HIGH"
    append_autonomy_audit(
        {
            "action_id": action_id,
            "action": "apply_release_to_cvm",
            "risk_level": risk,
            "decision": terminal_state,
            "approver": actor,
            "outcome": terminal_state,
            "event_type": "action_outcome",
            "policy": "high_risk_policy=auto_approve",
            "source": "fhd_auto_update.automatic",
            "metadata": {"outcome": safe_outcome},
        }
    )
    if success:
        from app.application.autonomy.approval_center import (
            reconcile_obsolete_release_actions,
        )

        superseded = reconcile_obsolete_release_actions(
            reference_action_id=action_id,
            resolved_by="system:release-reconciler",
        )
        if superseded:
            row = {**row, "superseded_count": len(superseded)}
    return row


@_ledger_transaction()
def reject_action(
    action_id: str,
    *,
    approver: str,
    reason: str = "",
    approval_id: str = "",
) -> dict[str, Any]:
    latest = _latest(action_id)
    if latest is None:
        raise ApprovalStateError(f"pending action not found: {action_id}")
    _check_retry_approval(latest, approval_id)
    if str(latest.get("state") or "") not in _AWAITING_REVIEW_STATES:
        raise ApprovalStateError(f"action {action_id} is not pending")
    actor = str(approver or "").strip()
    if not actor:
        raise ApprovalStateError("approver is required")
    _ACTION_EXECUTORS.pop(action_id, None)
    row = _append_ledger(
        {
            **latest,
            "state": "rejected",
            "approver": actor,
            "approval_id": approval_id,
            "rejection_reason": str(reason or "")[:1000],
            "rejected_at": _iso_now(),
        }
    )
    risk = (latest.get("risk_decision") or {}).get("risk_level") or "BLOCKED"
    append_autonomy_audit(
        {
            "action_id": action_id,
            "action": str(latest.get("action") or ""),
            "risk_level": risk,
            "decision": "rejected",
            "approver": actor,
            "outcome": "will_not_retry",
            "event_type": "approval",
            "source": "approval_resume",
            "metadata": {"approval_id": approval_id, "reason": str(reason or "")[:1000]},
        }
    )
    return row


__all__ = [
    "ApprovalStateError",
    "ExecutionNotDispatchableError",
    "complete_action",
    "complete_automatic_action",
    "get_action_state",
    "mark_approval_requested",
    "record_pending_action",
    "register_action_executor",
    "reject_action",
    "request_action",
    "resume_action",
]
