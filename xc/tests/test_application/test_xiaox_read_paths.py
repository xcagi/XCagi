"""No model or provider required. The original validators decide outcomes."""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest

from app.application.agent_runtime.chat import runtime_chat_payload
from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest
from app.domain.task_lifecycle.agent_runtime_results import (
    base_runtime_result,
    classify_runtime_result,
)
from app.domain.task_lifecycle.runtime_read_failures import read_diagnostics, read_gap
from app.infrastructure.xiaox.binding import XiaoxBinding, XiaoxBindingError
from app.infrastructure.xiaox.read_recovery import exhausted_query, known_value, recovery_view
from tests.fixtures.xiaox_goal_review import receipt


def _read(index, data=None, *, code=None):
    row = receipt(str(index))
    row.update(generation=1, params={"query": str(index)})
    row["fingerprint"] = canonical_digest({k: row[k] for k in ("tool_id", "action", "params")})
    proof = row["receipt"]
    call = proof["tool_calls"][0]
    call.update(tool_id=row["tool_id"], action=row["action"], params=deepcopy(row["params"]),
                call_id=f"tool-{index}", step_id=f"step-{index}", status="completed",
                output={"success": True, "data": data})
    if code:
        row["state"] = "failed"
        proof.update(status="failed", success=False, verified=False, verification={"accepted": False})
        call.update(status="failed", output={"success": False, "error_code": code})
    return row


@pytest.mark.parametrize(("body", "reason"), [
    ({"reason_code": "no_visible_source_records", "snapshots": [], "reference_status": "fresh"}, "no_visible_data"),
    ({"items": []}, "empty_result"), ([], "empty_result"), ({"rows": [], "total": 3}, ""),
    ({"rows": [], "has_more": True}, ""), ({"items": [{"quantity": 0}]}, ""),
])
def test_observations_are_not_facts(body, reason):
    row = _read(0, body)
    assert read_gap(row, [row]) == reason
    row["receipt"]["tool_calls"][0]["params"]["query"] = "different"
    assert not read_diagnostics([row])


@pytest.mark.parametrize(("code", "reason"), [
    ("source_no_evidence", "insufficient_evidence"),
    ("source_unavailable", "unavailable"),
    ("source_unauthorized", "access_denied"),
])
def test_read_block_keeps_original_pointer_and_no_user_action(code, reason):
    rows = [_read(0, {"rows": [{"value": 0}]}), _read(1, code=code)]
    saved = deepcopy(rows)
    result = base_runtime_result("parent")
    assert classify_runtime_result(result, rows, {}, "auto", "failed") == "blocked"
    assert result["read_evidence"]["gaps"][0]["reason"] == reason
    assert result["read_evidence"]["retained"][0]["call_id"] == rows[0]["call_id"]
    response = runtime_chat_payload(result)
    assert response["runtime_context_update"]["status"] == "blocked"
    assert response["runtime_context_update"]["agent_runtime_run_id"] == "parent"
    assert not response["needs_user_input"] and not response["business_completed"] and rows == saved
    rows[0].update(read_only=False, state="unknown")
    assert not read_diagnostics(rows)


def _binding():
    calls = {str(i): _read(i, code="source_no_evidence") for i in range(2)}
    runtime = {"generation": 1, "calls": calls, "runtime_config": {"max_model_calls": 1}}
    return XiaoxBinding(SimpleNamespace(run_id="parent", message="read", events=[], metadata={"xiaox_runtime": runtime}))


def test_fences_precede_new_contract_publication():
    binding = _binding()
    bridge = SimpleNamespace(store=SimpleNamespace(check_current=lambda *a, **kw: binding))
    assert recovery_view(bridge, binding)["stop"] == "insufficient_headroom"

    def revoked(*args, **kwargs):
        raise XiaoxBindingError("permission_denied", "expired")

    bridge.store.check_current = revoked
    view = recovery_view(bridge, binding)
    assert not view["alternatives"] and view["stop"] == "permission_denied"


def test_bound_rephrases_preserve_new_parameters_and_explicit_requests():
    binding = _binding()
    spec = SimpleNamespace(tool_id="products", action="query", read_only=True, risk="low",
                           approval_required=False, idempotent=True, input_schema={"properties": {"query": {"type": "string"}}})
    assert exhausted_query(binding, spec, {"query": "another"})
    assert not exhausted_query(binding, spec, {"query": "read"})
    assert not exhausted_query(binding, spec, {"query": "another", "page": 2})
    spec.input_schema["properties"]["query"]["enum"] = ["another"]
    assert not exhausted_query(binding, spec, {"query": "another"})


@pytest.mark.parametrize("value", [0, False, "given"])
def test_known_structured_fields_are_not_missing(value):
    run = _binding().run
    run.metadata["runtime_goal_contract"] = {"request": {"input_data": {"option": value}}}
    assert known_value(run, "option", ["given", "different"]) == value


@pytest.mark.parametrize(("code", "reason"), [
    ("invalid_search_query", "invalid_request"), ("search_unauthorized", "access_denied"),
    ("search_rate_limited", "rate_limited"), ("search_timeout", "timeout"),
    ("search_invalid_receipt", "invalid_response"), ("search_unavailable", "unavailable"),
    ("search_provider_timeout", "timeout"), ("search_provider_unavailable", "unavailable"),
    ("search_provider_invalid_response", "invalid_response"),
    ("search_provider_unknown_response", "unknown_response"),
    ("search_provider_rate_limited", "rate_limited"), ("search_provider_rejected", "refused"),
    ("search_provider_mixed_outcomes", "mixed"), ("search_no_candidates", "insufficient_evidence"),
    ("search_no_matching_sources", "insufficient_evidence"),
    ("search_no_attributable_passage", "insufficient_evidence"),
    ("search_evidence_budget_exhausted", "evidence_limit"), ("search_no_evidence", "insufficient_evidence"),
    ("future_unauthorized", "unknown_response"),
])
def test_wire_cause_survives_bound_feedback(code, reason):
    from app.domain.task_lifecycle.action_feedback import recovery_choices
    from app.domain.task_lifecycle.runtime_read_failures import read_execution_envelope

    row = _read(1, code=code)
    call = row["receipt"]["tool_calls"][0]
    call["output"] = read_execution_envelope(call["output"])
    call["metadata"] = {"error_code": call["output"]["error_code"]}
    detail = recovery_choices(row)["read_diagnostic"]
    assert detail["reason"] == reason == read_gap(row, [row])
    assert detail["error_code"] == (code if not code.startswith("future_") else "unknown_read_failure")
    assert detail["stop_origin"] == (reason in {"rate_limited", "access_denied", "refused"})
    call["metadata"]["error_code"] = "other"
    assert not read_diagnostics([row])


def test_mixed_and_partial_restrictions_outlive_interleaved_work():
    from app.infrastructure.xiaox.read_recovery import closed_request

    bad = _read(0, code="search_provider_mixed_outcomes")
    bad["receipt"]["tool_calls"][0]["output"]["provider_outcomes"] = ["provider_timeout", "provider_rejected"]
    good = _read(1, {"items": [{"quantity": 0}], "provider_outcomes": ["provider_rate_limited"]})
    report = read_diagnostics([bad, good])
    assert report["gaps"][0]["stop_origin"] and report["retained"][0]["stop_origin"]
    for row in (bad, good):
        args = {"tool_id": row["tool_id"], "action": "other", "params": {"query": "another"}}
        assert closed_request({"calls": {"original": row}}, "execute_action", args, last_slot=False)
        assert not closed_request({"calls": {"original": row}}, "execute_action",
                                  dict(args, tool_id="different"), last_slot=True)


def test_response_classification_cannot_relax_reconciliation():
    from app.domain.task_lifecycle.runtime_read_failures import read_execution_envelope

    for key in ("outcome", "reconciliation_required", "execution", "pending_approval", "needs_user_input"):
        value = {"error_code": "search_provider_unknown_response", "success": False, key: "unknown"}
        assert read_execution_envelope(value) is value


def test_last_slot_preserves_other_paths_and_receipt_access():
    from app.infrastructure.xiaox.read_recovery import closed_request

    runtime = _binding().metadata
    source = {"tool_id": "products", "action": "query"}
    assert closed_request(runtime, "capability_describe", source, last_slot=True)
    assert closed_request(runtime, "execute_read", dict(source, params={"query": "reformulated"}), last_slot=True)
    for change in ({"action": "list"}, {"params": {"query": "new", "page": 2}}, {"call_id": "0"}):
        assert not closed_request(runtime, "execute_action", {**source, **change}, last_slot=True)
    assert not closed_request(runtime, "task_evidence", source, last_slot=True)


@pytest.mark.parametrize("defect", [
    "write", "partial", "unknown", "approval", "cost", "receipt", "model", "artifact", "identity",
])
def test_stopped_turn_needs_the_complete_settled_snapshot(defect):
    from app.domain.task_lifecycle.runtime_read_failures import settled_read_stop

    row = _read(2, code="source_no_evidence")
    row.update(reservation_state="settled", reservation_units=0)
    runtime = {"calls": {row["call_id"]: row}, "tool_call_limit": {"reason": "tool_loop_detected"}}
    snapshot = deepcopy([row])
    assert settled_read_stop(runtime, snapshot)["gaps"][0]["reason"] == "insufficient_evidence"
    if defect == "write":
        row["read_only"] = False
    elif defect == "partial":
        snapshot.clear()
    elif defect == "unknown":
        row["receipt"]["reconciliation_required"] = True
    elif defect == "approval":
        row["receipt"]["pending_approval"] = True
    elif defect == "cost":
        row["reservation_units"] = 1
    elif defect == "receipt":
        row.pop("receipt")
    elif defect == "model":
        runtime["model_reconciliation_required"] = True
    elif defect == "artifact":
        row["isolated_artifact"] = True
    elif defect == "identity":
        row["fingerprint"] = "changed"
    assert not settled_read_stop(runtime, snapshot)
    if defect != "partial":
        assert not settled_read_stop(runtime)


def test_closed_query_is_not_a_new_dispatch_or_a_global_stop():
    from app.infrastructure.xiaox.read_recovery import closed_request

    binding = _binding()
    state = binding.metadata
    for row in state["calls"].values():
        row.update(free_query=True)
    before = deepcopy(state)
    target = {"tool_id": "products", "action": "query", "params": {"query": "next", "max_results": 4}}
    assert closed_request(state, "execute_action", target, last_slot=False)
    for other in ({"tool_id": "other"}, {"goal_node_id": "independent"}, {"call_id": "0"}):
        assert not closed_request(state, "execute_action", {**target, **other}, last_slot=False)
    assert state == before
