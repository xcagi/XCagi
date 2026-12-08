"""Shared lifecycle boundary regressions for native, graph and cross-module work."""

from __future__ import annotations

import pytest

from app.application.agent_orchestrator.run_models import AgentRun
from app.application.agent_orchestrator.task_execution_models import (
    cross_module_queue_outcome,
    dispatched_run_state,
    xiaox_queue_outcome,
)


@pytest.mark.parametrize(
    "pending",
    [
        {"pending_approval": True},
        {"requires_token": True},
        {"needs_user_input": True},
        {"execution_state": "queued"},
        {"execution_state": "running"},
        {"execution_state": "blocked"},
        {"status": "paused"},
        {"execution_accepted": True},
        {"execution": {"outcome": "unknown"}},
    ],
)
def test_native_completion_cannot_hide_unfinished_workflow_receipt(pending):
    run = AgentRun(user_id="owner", message="original task", status="completed")
    run.final_output = {"output": pending}
    assert dispatched_run_state(run)[0] != "succeeded"
    assert xiaox_queue_outcome(
        {"execution_state": "completed", "ok": True, "output": pending}
    ) == ("unknown", "needs_verification")


@pytest.mark.parametrize(
    "receipt, expected",
    [
        ({"execution_state": "completed", "ok": True, "output": "text"}, ("succeeded", "")),
        ({"execution_state": "running"}, ("waiting_approval", "")),
        ({"execution_state": "waiting_user", "requires_token": True}, ("waiting_auth", "")),
        ({"execution_state": "waiting_user", "needs_user_input": True}, ("waiting_input", "")),
        ({"execution_state": "waiting_user"}, ("waiting_approval", "")),
        ({"execution_state": "cancelled", "pending_approval": True}, ("cancelled", "")),
        ({"execution_state": "failed", "error_code": "model_error"}, ("failed", "model_error")),
    ],
)
def test_native_lifecycle_retains_original_qualified_states(receipt, expected):
    assert xiaox_queue_outcome(receipt) == expected


@pytest.mark.parametrize(
    "status, checkpoint, receipt, expected",
    [
        ("completed", True, {"success": True}, ("succeeded", "")),
        ("completed", True, {"success": True, "verification_status": "partial"}, ("succeeded", "")),
        ("failed", True, {"success": False}, ("failed", "cross_module_failed")),
        ("rejected", True, {"success": False}, ("failed", "approval_rejected")),
        ("queued", False, {"success": False}, ("failed", "approval_rejected")),
        ("running", True, {"success": True}, ("unknown", "needs_verification")),
        ("completed", True, {"success": False}, ("unknown", "needs_verification")),
        ("completed", True, {"success": 1}, ("unknown", "needs_verification")),
        (
            "completed",
            True,
            {"success": True, "execution_accepted": True},
            ("unknown", "needs_verification"),
        ),
        (
            "completed",
            True,
            {"success": True, "execution": {"outcome": "unknown"}},
            ("unknown", "needs_verification"),
        ),
        (
            "completed",
            True,
            {"success": True, "workflow_executed": False},
            ("unknown", "needs_verification"),
        ),
    ],
)
def test_cross_module_queue_outcome_preserves_original_settlement(
    status, checkpoint, receipt, expected
):
    run = AgentRun(user_id="owner", message="original import", status=status)
    run.metadata["runtime_context"] = {"cross_module_checkpoint": {}} if checkpoint else {}
    assert cross_module_queue_outcome(run, {"workflow_executed": True, **receipt}) == expected
