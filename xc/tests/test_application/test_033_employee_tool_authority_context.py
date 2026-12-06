"""033: employee execution authority stays server-issued throughout a task."""

import pytest

from app.application.agent_orchestrator.run_models import AgentRun
from app.application.agent_orchestrator.runtime_context import (
    RuntimeContextOwnershipError,
    merge_runtime_context,
    without_runtime_identity,
)
from app.application.agent_orchestrator.tool_permission import (
    merge_turn_context,
    overlay_resume_context,
    seal_server_context,
)


@pytest.mark.parametrize(
    ("field", "original", "forged"),
    [
        ("employee_id", "clerk", "manager"),
        ("employee_tool_allowlist", ["customers.query"], ["customers"]),
        ("employee_tool_allowlist", [], ["customers.query"]),
        ("employee_tool_allowlist", ["customers.query"], None),
        ("_employee_gate_contract", "original-contract", "forged-contract"),
    ],
)
def test_employee_authority_cannot_be_injected_or_replaced(field, original, forged):
    stored = {field: original}
    incoming = {field: forged, "message": "continue"}
    assert without_runtime_identity(incoming) == {"message": "continue"}
    assert incoming[field] == forged
    assert field not in merge_turn_context({}, incoming)
    assert field not in overlay_resume_context({}, incoming)
    assert merge_turn_context(stored, incoming)[field] == original
    assert overlay_resume_context(stored, incoming)[field] == original

    run = AgentRun(user_id="17", message="original")
    run.metadata["runtime_context"] = stored
    with pytest.raises(RuntimeContextOwnershipError):
        merge_runtime_context(run, incoming)
    assert run.metadata["runtime_context"] == stored
    assert merge_runtime_context(run, stored) == stored
    assert merge_runtime_context(run, {"message": "continue"})[field] == original

    run.metadata["runtime_context"] = {}
    if forged is not None:
        with pytest.raises(RuntimeContextOwnershipError):
            merge_runtime_context(run, incoming)


def test_server_issued_employee_authority_is_preserved(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    original = {
        "employee_id": "clerk",
        "employee_tool_allowlist": [],
        "_employee_gate_contract": "server-issued-contract",
    }
    context = seal_server_context(original)
    assert {key: context[key] for key in original} == original
