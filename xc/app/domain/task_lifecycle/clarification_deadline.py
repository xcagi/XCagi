"""Identity, timing and unexecuted-target rules for a native input wait."""

from __future__ import annotations

from datetime import datetime

from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest


def pending_question(run):
    if run is None or run.status != "waiting_user":
        return {}
    value = run.final_output.get("clarification")
    return value if isinstance(value, dict) else {}


def clarification_event_step_id(event):
    data = event.data if isinstance(event.data, dict) else {}
    clarification = data.get("clarification")
    return clarification.get("step_id") if isinstance(clarification, dict) else None


def unexecuted_target(run, step_id):
    step = next((s for s in run.steps if s.step_id == step_id), None)
    if step is None or (step.tool_id, step.action, step.status) != (
        "clarify",
        "ask",
        "waiting_user",
    ):
        return None
    target = next((s for s in run.steps if s.node_id == step.params.get("target_node_id")), None)
    if target is None or target.status != "pending" or target.attempt_count:
        return None
    if any(call.step_id in (target.step_id, step.step_id) for call in run.tool_calls):
        return None
    return step, target


def input_wait_binding(run, step, target, event_id, deadline, tenant_id):
    return canonical_digest(
        {
            "run": run.run_id,
            "owner": run.user_id,
            "tenant": tenant_id,
            "plan": run.plan_id,
            "wait": event_id,
            "deadline": deadline,
            "step": step.step_id,
            "question": step.params,
            "target": target.node_id,
            "target_step": target.step_id,
            "tool": target.tool_id,
            "action": target.action,
            "parameters": target.params,
        }
    )


def input_deadline_elapsed(run, now, tenant_id):
    """True at or after the original cutoff, None if its evidence cannot be verified."""
    question = pending_question(run)
    receipt = question.get("input_deadline")
    parts = unexecuted_target(run, question.get("step_id"))
    if not isinstance(receipt, dict) or not parts:
        return None
    step, target = parts
    event, at = receipt.get("wait_event"), receipt.get("at")
    if not isinstance(at, str) or not any(
        e.event_id == event
        and e.run_id == run.run_id
        and e.event_type == "step.clarification_required"
        and clarification_event_step_id(e) == step.step_id
        for e in run.events
    ):
        return None
    if receipt != step.output.get("input_deadline"):
        return None
    try:
        binding = input_wait_binding(run, step, target, event, at, tenant_id)
    except (TypeError, ValueError, RecursionError):
        # Persisted parameters may not be representable as strict canonical JSON.
        return None
    if receipt.get("binding") != binding:
        return None
    try:
        return datetime.fromisoformat(now) >= datetime.fromisoformat(at)
    except (ValueError, TypeError):
        return None
