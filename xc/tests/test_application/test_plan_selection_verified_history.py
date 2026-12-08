"""Exercise the production recovery-plan selector against observations from fresh SQL runs."""

from __future__ import annotations

import copy
from types import SimpleNamespace

from app.application.agent_orchestrator.plan_selection_feedback import selection_outcome
from app.application.agent_orchestrator.run_models import AgentRun
from app.db.models import PurchaseUnit
from app.domain.task_lifecycle.plan_selection import selection_digest
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.test_application.test_xiaox_plan_revisions import _failed_native_child
from tests.test_application.test_xiaox_plan_selection import (
    _evaluate,
    _execute_claim,
    _query_candidates,
    _register_candidates,
    _submit,
)
from tests.test_application.test_xiaox_plan_selection import review_transport as review_transport
from tests.test_application.test_xiaox_tools import _bind_goal
from tests.test_application.test_xiaox_tools import bridge_setup as bridge_setup


def test_host_selects_from_five_verified_sql_recoveries(bridge_setup, monkeypatch, review_transport):
    """The host compares one prefix query with two exact reads of the same customer records."""
    original = bridge_setup
    names = ("history-Alpha", "history-Beta")
    with original.actor.factory.begin() as db:
        db.add_all(
            PurchaseUnit(unit_name=name, tenant_id=original.actor.tenant_id, is_active=True)
            for name in names
        )

    def evaluate(*, only_serial=False, different_parameters=False):
        parent = AgentRun(
            original.run.user_id, "查阅 history-Alpha 和 history-Beta 的客户档案", status="running"
        )
        parent.metadata["runtime_context"] = copy.deepcopy(original.actor.context)
        _bind_goal(parent, kind="read")
        original.store.repository.save(parent)
        setup = SimpleNamespace(
            actor=original.actor,
            store=original.store,
            run=parent,
            grant=original.store.create(parent.run_id),
            bridge=original.bridge,
        )
        child, args, _, _ = _failed_native_child(setup, monkeypatch)
        proposal = _query_candidates(setup, args, register=False)
        serial, direct = proposal["candidate_set"]["candidates"]
        for node, name in zip(serial["revision"]["nodes"], names, strict=True):
            node["params"]["keyword"] = name
        if different_parameters:
            serial["revision"]["nodes"][-1]["params"]["keyword"] = "history-Bet"
        direct["revision"]["nodes"][0]["params"]["keyword"] = "history-"
        options = [serial] if only_serial else [serial, direct]
        result = _evaluate(setup, _register_candidates(setup, "original", options))
        stored = setup.store.repository.get(child.run_id).metadata["plan_selection"]
        return setup, child.run_id, result, stored

    def execute(planned, expected_filters):
        setup, child_id, result, _ = planned
        assert _submit(setup, result)["revision_committed"]
        _, completed = _execute_claim(setup, child_id)
        assert completed.status == "completed"
        calls = completed.tool_calls[1:]  # the original, failed read is preserved
        assert [call.params["keyword"] for call in calls] == expected_filters
        customers = sorted(row["customer_name"] for call in calls for row in call.output["data"])
        assert customers == list(names)
        outcome = selection_outcome(completed)
        assert outcome["success"] is True
        assert set(outcome["verified_call_ids"]) == {call.call_id for call in calls}
        return outcome

    def serial_signal(stored):
        return next(
            row["signals"]["success"]
            for row in stored["evaluations"]
            if row["candidate_id"] == "long"
        )

    observed = [execute(evaluate(only_serial=True), list(names)) for _ in range(4)]
    control = evaluate()
    assert len(control[-1]["history_evidence"]["outcomes"]) == 4
    assert serial_signal(control[-1])["source"] == "model_estimate"
    assert control[2]["decision"]["selected_candidate_id"] == "short"
    direct_outcome = execute(control, ["history-"])
    observed.append(execute(evaluate(only_serial=True), list(names)))

    changed = evaluate(different_parameters=True)
    assert serial_signal(changed[-1])["source"] == "model_estimate"
    assert changed[2]["decision"]["selected_candidate_id"] == "short"
    measured = evaluate()
    stored = measured[-1]
    history = stored["history_evidence"]["outcomes"]
    serial_rows = [row for row in history if row["selected_strategy"] == "serial"]
    assert {row["run_id"] for row in serial_rows} == {row["run_id"] for row in observed}
    expected_runs = {row["run_id"] for row in [*observed, direct_outcome]}
    assert {row["run_id"] for row in history} == expected_runs
    assert len({row["plan_fingerprint"] for row in serial_rows}) == 1
    assert len({row["decision_id"] for row in serial_rows}) == 5
    signal = serial_signal(stored)
    assert signal["source"] == "measured" and signal["value"] == 1.0
    observation_ids = [row["observation_id"] for row in serial_rows]
    assert signal["evidence_digest"] == selection_digest(observation_ids)
    assert measured[2]["decision"]["selected_candidate_id"] == "long"
    assert measured[2]["decision"]["solver"] == "ortools_cp_sat"
    assert measured[2]["decision"]["status"] == "OPTIMAL"
    assert len(review_transport) == 16
    execute(measured, list(names))
