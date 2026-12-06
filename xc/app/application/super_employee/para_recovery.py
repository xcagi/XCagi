"""Observe and settle the last uncertain ACK of one original, approved Para action."""

from __future__ import annotations

import hmac
from dataclasses import replace

from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest as canonical_hash


def pending_original(step, call) -> bool:
    if (step.tool_id, step.action) != ("super_employee", "execute") or call is None:
        return False
    from app.application.super_employee.dispatch import _digest

    output = call.output
    native = output.get("external_receipt")
    if not isinstance(native, dict):
        return False
    receipt = native.get("dispatch") or {}
    if not isinstance(receipt, dict):
        return False
    plan, devices = receipt.get("plan"), receipt.get("devices")
    if not (
        call.status == "failed"
        and step.status in {"failed", "completed"}
        and step.output == output
        and output.get("success") is False
        and output.get("retryable") is False
        and output.get("execution_state") == "dispatch_unknown"
        and output.get("request_id") == step.params.get("request_id") == receipt.get("request_id")
        and call.params == step.params
        and receipt.get("status") == "dispatch_unknown"
        and receipt.get("dispatcher") == "para_api"
        and receipt.get("accepted") is False
        and receipt.get("reconciliation_required") is True
        and receipt.get("pending_request_id")
        and not receipt.get("unexpected_task_id")
        and isinstance(plan, list)
        and isinstance(devices, list)
        and len(plan) == len(devices) + 1
        and _digest(plan) == receipt.get("plan_sha256")
    ):
        return False
    last = plan[-1]
    if not isinstance(last, dict) or not isinstance(last.get("body"), dict):
        return False
    body = dict(last["body"])
    if receipt.get("task_id"):
        body["task_id"] = receipt["task_id"]
    return bool(
        last.get("client_request_id") == receipt["pending_request_id"]
        and body.get("device_id") == receipt.get("pending_device_id")
        and _digest(body) == receipt.get("pending_payload_sha256")
    )


def observe(service, *, run, step, call, original, receipt, stored):
    from app.application.agent_orchestrator.approval_grant import approval_scope_matches
    from app.application.super_employee.relay import observe_remote, report

    unavailable = report("inconclusive", "external_para_original_ack_unavailable")
    if not approval_scope_matches(run, step):
        return unavailable
    # The source is the immutable worker output. Independently prove the original
    # key, request digest, parent and device, even if a UI already polled the outbox.
    recovered = service._dispatching.read_original_receipt(receipt)
    if not recovered or recovered.get("accepted") is not True:
        return unavailable
    identity = ("task_id", "devices")
    if any(stored.get(k) != recovered.get(k) for k in identity):
        frozen = (*identity, "pending_request_id", "pending_payload_sha256", "pending_device_id")
        if any(stored.get(k) != receipt.get(k) for k in frozen):
            return unavailable
        # The owned reader takes the ordinary outbox lock and never dispatches.
        service.read_dispatch_receipt(
            user_id=int(run.user_id), request_id=step.params["request_id"], task_id=""
        )
    observed = observe_remote(
        service, run=run, step=step, call=call, original=original, receipt=recovered
    )
    if observed is None or observed["status"] != "verified":
        return observed or unavailable
    proof = observed["checks"][0]["evidence"]
    return report(
        "verified",
        "external_para_original_ack_verified",
        **proof,
        devices=recovered["devices"],
        original_request_sha256=canonical_hash(receipt["pending_request_id"]),
        original_payload_sha256=receipt["pending_payload_sha256"],
    )


def observation_signature(call, report):
    if (
        (call.tool_id, call.action) != ("super_employee", "execute")
        or report.get("code") != "external_para_original_ack_verified"
        or report.get("status") != "verified"
        or report.get("accepted") is not True
    ):
        return None
    from app.infrastructure.auth.agent_mod_scope import _actor_proof

    return _actor_proof(
        {
            "purpose": "xcagi.para.original-ack-observation.v1",
            "report": {
                k: v
                for k, v in report.items()
                if k not in {"para_original_ack_proof", "report_sha256"}
            },
        }
    )


def verified_original(run, step, call):
    from app.application.agent_orchestrator.result_verification import _accepted_report_valid

    if not pending_original(step, call):
        return False
    report = call.metadata.get("verification") or {}
    signature = report.get("para_original_ack_proof")
    expected = observation_signature(call, report)
    return bool(
        expected
        and isinstance(signature, str)
        and signature.isascii()
        and hmac.compare_digest(signature, expected)
        and _accepted_report_valid(run, step, call)
    )


def completed_projection(run):
    """Expose the proven external identity while retaining the original tool output."""
    if len(run.steps) != 1 or len(run.tool_calls) != 1:
        return None
    step, call = run.steps[0], run.tool_calls[0]
    if not verified_original(run, step, call):
        return None
    evidence = call.metadata["verification"]["checks"][0]["evidence"]
    return {
        "request_id": step.params["request_id"],
        "dispatcher": "para_api",
        "task_id": evidence["task_id"],
        "status": "completed",
        "task_status": "completed",
        "accepted": True,
        "queued": False,
        "reconciliation_required": False,
        "devices": evidence["devices"],
        "plan_sha256": evidence["plan_sha256"],
    }


def can_settle(run, previous):
    """Only the sole blocked original effect can settle; keep its failed raw call."""
    from app.domain.task_lifecycle.agent_runtime_results import model_unsettled

    if (
        len(previous.steps) != 1
        or len(run.steps) != 1
        or len(run.tool_calls) != 1
        or len(previous.tool_calls) != 1
    ):
        return False
    before, after = previous.steps[0], run.steps[0]
    previous_call, updated_call = previous.tool_calls[0], run.tool_calls[0]
    if (
        (before.tool_id, before.action) != ("super_employee", "execute")
        or previous.status != "blocked"
        or before.status != "failed"
        or after.status != "completed"
    ):
        return False
    previous_meta = {k: v for k, v in previous_call.metadata.items() if k != "verification"}
    updated_meta = {k: v for k, v in updated_call.metadata.items() if k != "verification"}
    fence = previous.metadata.get("recovery") or {}
    return bool(
        run.status == previous.status
        and replace(after, status="failed") == before
        and replace(previous_call, metadata=previous_meta)
        == replace(updated_call, metadata=updated_meta)
        and previous_call.status == updated_call.status == "failed"
        and previous.metadata.get("non_retryable") is True
        and fence.get("state") == "manual_reconciliation_required"
        and fence.get("error_code") == "tool_outcome_unknown"
        and fence.get("step_ids") == [before.step_id]
        and previous.plan_id == run.plan_id
        and previous.metadata.get("plan") == run.metadata.get("plan")
        and not any(
            previous.metadata.get(k)
            for k in ("reserved_cost_units", "stream_interruption", "compensated_node_ids")
        )
        and not any(
            model_unsettled(previous.metadata.get(k) or {})
            for k in ("xiaox_runtime", "codex_runtime")
        )
        and verified_original(run, after, updated_call)
    )
