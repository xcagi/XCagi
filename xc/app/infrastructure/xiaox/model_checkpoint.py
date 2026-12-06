"""Bind a host-only recovery wait to the original interrupted model request."""

from __future__ import annotations

from typing import Any

from app.application.agent_orchestrator.run_lifecycle import requires_retry_reconciliation
from app.application.agent_runtime.goal_admission import INVENTORY_KEY, review_input_identity
from app.application.agent_runtime.verification_budget import JOB_KEY, VERIFIER_VERSION
from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest
from app.domain.task_lifecycle.agent_runtime_results import (
    receipt_settled_failure,
    receipt_verified,
)
from app.domain.task_lifecycle.goal_review_models import reviews_at_delivery
from app.infrastructure.xiaox.lifecycle import native_attempt_unsettled, native_terminal_observed


def missing_reconciled_inventory_response(call: dict[str, Any]) -> bool:
    """Older readbacks settled the model request without publishing its inventory checkpoint."""
    return (
        call.get("state") == "completed"
        and call.get("purpose") == "execution"
        and bool(call.get("inventory_job_id"))
        and isinstance(call.get("reconciled_response"), dict)
        and "inventory_response" not in call
        and "inventory_response_digest" not in call
    )


def original_model_response(
    call: dict[str, Any], terminal: Any, response_model: str
) -> dict[str, Any] | None:
    """Require the platform's terminal response to match every known original response witness."""
    if (
        not isinstance(terminal, dict)
        or terminal.get("model") != response_model
        or call.get("observed_model") not in (None, "", response_model)
        or terminal.get("status") not in ("completed", "failed", "incomplete")
        or terminal.get("fallback_used")
        or terminal.get("_fallback_used")
        or (
            call.get("provider_response_id")
            and terminal.get("id") != call["provider_response_id"]
        )
    ):
        return None
    digest = canonical_digest(terminal)
    if (
        ("provider_response_digest" in call and call["provider_response_digest"] != digest)
        or (
            "reconciled_response" in call
            and canonical_digest(call["reconciled_response"]) != digest
        )
        or any(
            (field in call and canonical_digest(call[field]) != digest)
            or (field + "_digest" in call and call[field + "_digest"] != digest)
            for field in ("verification_response", "inventory_response")
        )
    ):
        return None
    return terminal


def _checkpoint_kind(run: Any, call: dict, rows: list[dict]) -> str:
    runtime = run.metadata["xiaox_runtime"]
    if native_attempt_unsettled(runtime) or not all(
        receipt_verified(row) or receipt_settled_failure(row) for row in rows
    ):
        return ""
    if call.get("gateway_kind") != "market" or not call.get("receipt_endpoint"):
        return ""
    if call.get("purpose") == "verification":
        job = run.metadata.get(JOB_KEY) or {}
        checkpoint = job.get("batch_checkpoint")
        batch_id = (
            f"batch-{len(checkpoint.get('reports') or [])}"
            if isinstance(checkpoint, dict)
            else None
        )
        if (
            call.get("verification_batch_id") == batch_id
            and (job.get("progress") or {}).get("batch_id") == batch_id
            and native_terminal_observed(runtime)
            and job.get("state") in {"pending", "running"}
            and job.get("generation") == runtime.get("generation")
            and call.get("verification_job_id") == job.get("job_id")
            and call.get("verification_input_digest") == job.get("input_digest")
            and job.get("version") == call.get("verification_version") == VERIFIER_VERSION
            and job.get("job_id")
            and job.get("input_digest")
        ):
            return "verification"
    elif (
        call.get("purpose") == "execution"
        and not run.metadata.get(JOB_KEY)
        and not reviews_at_delivery(run.metadata.get("runtime_goal_contract") or {})
    ):
        job = run.metadata.get(INVENTORY_KEY) or {}
        phase = job.get("phase")
        if "batch" in job:
            phase = f"{phase}:{job['batch']}"
        if (
            not rows
            and not run.tool_calls
            and not runtime.get("runtime_attempt")
            and not runtime.get("thread_id")
            and job.get("state") == "running"
            and job.get("generation") == runtime.get("generation")
            and job.get("job_id")
            and call.get("inventory_job_id") == job["job_id"]
            and phase
            and call.get("inventory_phase") == phase
            and job.get("request_digest")
            and call.get("inventory_request_digest") == job["request_digest"]
        ):
            return "inventory"
    return ""


def pending_model_checkpoint(run: Any, rows: list[dict]) -> str:
    """Only a unique host checkpoint may park independently of a native turn."""
    runtime = run.metadata.get("xiaox_runtime") or {}
    calls = runtime.get("model_requests") or {}
    if (
        requires_retry_reconciliation(run)
        or run.metadata.get("stream_interruption")
        or runtime.get("waiting_input")
        or not isinstance(calls, dict)
        or not all(isinstance(row, dict) for row in calls.values())
    ):
        return ""
    pending = [key for key, row in calls.items() if row.get("state") not in {"completed", "failed"}]
    if len(pending) != 1:
        return ""
    key = pending[0]
    call = calls[key]
    if call.get("state") != "unknown" or not _checkpoint_kind(run, call, rows):
        return ""
    return key


def checkpoint_recovery_exhausted(run: Any, request_id: str) -> bool:
    runtime = run.metadata["xiaox_runtime"]
    row = runtime["model_requests"][request_id]
    verification = row.get("purpose") == "verification"
    job = run.metadata[JOB_KEY if verification else INVENTORY_KEY]
    count = job.get("attempts" if verification else "recovery_count")
    return type(count) is not int or count >= 3 or count < 0


def settled_model_checkpoint(run: Any, rows: list[dict], request_id: str) -> bool:
    """Opening this wait requires the exact settled response, even after a restart."""
    result = run.final_output.get("xiaox_result") or {}
    runtime = run.metadata.get("xiaox_runtime") or {}
    if not request_id or result.get("pending_model_checkpoint") != request_id:
        return False
    call = (runtime.get("model_requests") or {}).get(request_id) or {}
    kind = _checkpoint_kind(run, call, rows)
    terminal = call.get("reconciled_response")
    return bool(
        kind
        and call.get("state") == "completed"
        and call.get("model_identity_verified") is True
        and isinstance(terminal, dict)
        and call.get(f"{kind}_response") == terminal
        and call.get(f"{kind}_response_digest") == canonical_digest(terminal)
    )


def record_checkpoint_rejection(run: Any, request_id: str, call: dict) -> None:
    """Close only the wait that observed this exact authoritative failed request."""
    result = run.final_output.get("xiaox_result") or {}
    if (
        run.status != "blocked"
        or result.get("pending_model_checkpoint") != request_id
        or call.get("state") != "failed"
        or call.get("gateway_receipt_state") != "completed"
        or not (
            isinstance(call.get("reconciled_rejection"), dict)
            or (call.get("reconciled_response") or {}).get("status") in {"failed", "incomplete"}
        )
    ):
        return
    diagnostic = call.get("diagnostic") or {}
    message = diagnostic.get("failure_reason") if call.get("reconciled_rejection") else None
    reason = diagnostic.get("failure_kind") if call.get("reconciled_rejection") else None
    message = message or "已核对原模型请求的终态与计量，该请求未完成。"
    updates = {
        "exit_status": "model_checkpoint_failed",
        "execution_state": "blocked",
        "error_code": reason or "model_checkpoint_failed",
        "error": message,
        "output": message,
        "resume_required": False,
        "retryable": False,
        "reconciliation_required": False,
        "needs_verification": False,
        "settled_model_checkpoint": request_id,
    }
    returned = (
        row.get("result")
        for row in (run.metadata.get("runtime_requests") or {}).values()
        if isinstance(row, dict) and row.get("state") == "returned"
    )
    for value in [result, *returned]:
        if isinstance(value, dict) and value.get("pending_model_checkpoint") == request_id:
            value.update(updates)
            value.pop("pending_model_checkpoint")
    run.error = message


def verification_replay_response(binding: Any, job: dict, *, verification_only: bool) -> dict | None:
    """Read the exact response that released a parked review under its original queue claim."""
    from app.infrastructure.xiaox.binding import XiaoxBindingError

    metadata = binding.run.metadata
    pending = metadata.get("_xiaox_queued_request") or {}
    request_key = metadata.get("runtime_current_request_key")
    admitted = (metadata.get("runtime_requests") or {}).get(request_key) or {}
    checkpoint = admitted.get("model_checkpoint_request_id")
    calls = binding.metadata.get("model_requests") or {}
    pinned = verification_only and (
        checkpoint is not None or "model_checkpoint_request_id" in pending
    )
    error = "原核验检查点与已结算的模型响应不一致"
    if pinned:
        if (
            not isinstance(checkpoint, str)
            or not checkpoint
            or pending.get("model_checkpoint_request_id") != checkpoint
            or pending.get("request_key") != request_key
            or admitted.get("source") != "independent_goal_verification"
        ):
            raise XiaoxBindingError("goal_verification_evidence_changed", error)
        candidates = (calls.get(checkpoint) or {},)
    else:
        progress = job.get("progress") or {}
        if progress.get("state") == "response_received":
            return progress
        candidates = reversed(list(calls.values()))

    batch = job.get("batch_checkpoint")
    batch_id = f"batch-{len(batch.get('reports') or [])}" if batch else None
    for call in candidates:
        raw = call.get("verification_response")
        if (
            call.get("state") != "completed"
            or not isinstance(raw, dict)
            or call.get("verification_job_id") != job["job_id"]
            or call.get("verification_input_digest") != job["input_digest"]
            or (batch and call.get("verification_batch_id") != batch_id)
        ):
            continue
        digest = canonical_digest(raw)
        if call.get("verification_response_digest") != digest:
            continue
        if pinned and (
            call.get("purpose") != "verification"
            or call.get("verification_version") != VERIFIER_VERSION
            or call.get("verification_batch_id") != batch_id
            or call.get("reconciled_response") != raw
            or call.get("model_identity_verified") is not True
        ):
            continue
        return {
            "state": "response_received",
            "response": raw,
            "verifier_version": VERIFIER_VERSION,
            "response_digest": digest,
            "attempt": 1,
            "batch_id": call.get("verification_batch_id"),
            "input": review_input_identity(job),
        }
    if pinned:
        raise XiaoxBindingError("goal_verification_evidence_changed", error)
    return None


def queued_checkpoint_source(parent: Any, *, verification_only: bool) -> str:
    """Validate a marked wakeup before it can enter ordinary native execution."""
    from app.infrastructure.xiaox.binding import XiaoxBindingError

    queued = parent.metadata.get("_xiaox_queued_request") or {}
    if queued.get("state") != "queued":
        return ""
    key = parent.metadata.get("runtime_current_request_key")
    requests = parent.metadata.get("runtime_requests") or {}
    admitted = requests.get(key) or {}
    queued_row = requests.get(queued.get("request_key")) or {}
    marker = "model_checkpoint_request_id"
    if not any(marker in row for row in (queued, admitted, queued_row)):
        return ""
    original_id = admitted.get(marker)
    source = admitted.get("source")
    if (
        not isinstance(original_id, str)
        or not original_id
        or original_id != queued.get(marker)
        or key != queued.get("request_key")
        or admitted.get("state") != "queued"
    ):
        raise XiaoxBindingError(
            "goal_verification_evidence_changed", "原模型检查点与队列受理身份不一致"
        )
    job = parent.metadata.get(JOB_KEY if verification_only else INVENTORY_KEY) or {}
    if not job.get("job_id") or admitted.get("digest") != job["job_id"]:
        raise XiaoxBindingError("goal_verification_evidence_changed", "原模型检查点已变化")
    if verification_only and source == "independent_goal_verification":
        return source
    contract = parent.metadata.get("runtime_goal_contract")
    if (
        source == "independent_goal_inventory"
        and not verification_only
        and not parent.metadata.get(JOB_KEY)
        and isinstance(contract, dict)
        and contract
        and not reviews_at_delivery(contract)
    ):
        return source
    raise XiaoxBindingError("goal_verification_evidence_changed", "原检查点与当前运行阶段不一致")


async def resume_stored_inventory(store: Any, run_id: str, config: Any, generation: int) -> None:
    """Finish only the pre-delivery inventory already bound to this recovered request."""
    import asyncio

    from app.application.agent_runtime.goal_admission import (
        advance_goal_inventory,
        prepare_goal_inventory,
    )
    from app.application.agent_runtime.goal_verification_task import invoke_goal_inventory
    from app.infrastructure.xiaox.binding import XiaoxBindingError

    binding = store.get(run_id)
    parent = binding.run
    if queued_checkpoint_source(parent, verification_only=False) != "independent_goal_inventory":
        raise XiaoxBindingError("goal_inventory_changed", "缺少执行前检查点的原队列回执")
    key = parent.metadata["_xiaox_queued_request"]["model_checkpoint_request_id"]

    def consume(run, runtime):
        job = prepare_goal_inventory(run, runtime)
        call = (runtime.get("model_requests") or {}).get(key, {})
        if (
            not isinstance(call.get("reconciled_response"), dict)
            or call.get("inventory_response") != call["reconciled_response"]
            or _checkpoint_kind(run, call, []) != "inventory"
        ):
            raise XiaoxBindingError("goal_inventory_changed", "原执行前检查点与已结算响应不一致")
        updated = advance_goal_inventory(run, runtime)
        if updated == job:
            raise XiaoxBindingError("goal_inventory_changed", "未能消费已核验的原执行前响应")

    binding = store.update(run_id, consume, generation=generation)
    while binding.run.metadata[INVENTORY_KEY]["state"] == "running":
        # Any remaining phase is distinct from the response consumed above.
        # Its original authorization, request ceiling and time/cost budgets apply.
        prior = binding.run.metadata[INVENTORY_KEY]
        await asyncio.to_thread(invoke_goal_inventory, binding, config)
        binding = store.update(run_id, advance_goal_inventory, generation=generation)
        if binding.run.metadata[INVENTORY_KEY] == prior:
            raise XiaoxBindingError("goal_inventory_changed", "原检查点未收到已结算的下一阶段响应")
