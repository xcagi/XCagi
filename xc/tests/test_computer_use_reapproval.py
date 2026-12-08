"""Stale actions need host proof to enter the original run's plan-revision flow."""

from __future__ import annotations

import copy
import json
import time

import pytest

from app.application.agent_orchestrator.plan_revision import PlanRevision, goal_digest
from app.application.agent_orchestrator.plan_revision_storage import prepare_plan_revision
from app.application.agent_orchestrator.redecomposition import (
    RedecompositionBlocked,
    build_redecomposition_context,
    recovery_learning_candidate,
    recovery_learning_metadata,
    reserve_redecomposition_attempt,
)
from app.application.agent_orchestrator.verification_surface import attested_stale_desktop_result
from app.application.computer_use import ComputerUseService
from app.desktop_automation import computer_desktop
from app.domain.task_lifecycle.results import execution_result_proven_not_executed
from tests.fixtures.computer_use_runtime import agent_setup as agent_setup
from tests.fixtures.computer_use_runtime import request_desktop_effect
from tests.fixtures.computer_use_runtime import trusted_actor as trusted_actor
from tests.fixtures.desktop_display import FakeGui


@pytest.fixture
def moved_target(agent_setup, monkeypatch, request):
    agent, repo, actor = agent_setup
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
    monkeypatch.setenv("DISPLAY", ":fixture")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    gui = FakeGui()
    desktop = computer_desktop.PyAutoGuiComputer(gui=gui)
    monkeypatch.setattr(ComputerUseService, "_desktop", staticmethod(lambda: desktop))
    monkeypatch.setattr(computer_desktop, "_capture_allowed", lambda: None)
    monkeypatch.setattr(computer_desktop.windows_controls, "inspect_window_controls", lambda: None)
    monkeypatch.setattr(computer_desktop.MacDriver, "accessibility_trusted", lambda _: True)
    scenario = getattr(request, "param", None)
    visual = scenario in {"visual", "visual_sales"}

    def ground(image, query, size):
        return {
            "source": "local_ui_tars" if visual else "local_ocr",
            "status": "candidate",
            "coordinate_space": "input",
            "candidate": {"x": 3 if image.getpixel((0, 0))[0] else 9, "y": 5},
        }

    if visual:
        from app.desktop_automation import visual_grounding

        monkeypatch.setattr(computer_desktop.platform, "system", lambda: "Windows")
        monkeypatch.setattr(
            computer_desktop.windows_controls,
            "inspect_window_controls",
            lambda: {
                "truncated": False,
                "window_handle": 33,
                "process_id": 77,
                "input_size": list(gui.size()),
                "controls": [],
            },
        )
        monkeypatch.setattr(
            computer_desktop.control_grounding,
            "ground_text",
            lambda *_: {"source": "local_ocr", "status": "no_reliable_match"},
        )
        monkeypatch.setattr(visual_grounding, "ground_visual", ground)
    else:
        monkeypatch.setattr(computer_desktop.control_grounding, "ground_text", ground)
    if scenario == "uncertain_io":
        from app.application.tool_execution_deadline import invocation_deadline

        execute = desktop.execute

        def uncertain_execute(*args, **kwargs):
            with invocation_deadline(time.monotonic() + 60) as budget:
                budget.uncertain.append({"kind": "http_transport_error", "method": "POST"})
            return execute(*args, **kwargs)

        monkeypatch.setattr(desktop, "execute", uncertain_execute)
    service = ComputerUseService()
    snapshot = service.invoke(
        "computer_observe",
        {
            "grounding_query": "Record",
            "grounding_mode": "visual" if visual else "text",
        },
        actor,
    )
    input_step = (
        {"action": "click_visual", "query": "Record", **snapshot["grounding"]["candidate"]}
        if visual
        else {"action": "click_text", "text": "Record"}
    )
    params = {
        "target": "desktop",
        "request_id": "original",
        "snapshot_id": snapshot["snapshot_id"],
        "steps": [input_step],
    }
    if scenario == "visual_sales":
        from app.db.models import SalesOrder
        from app.db.session import SessionLocal
        from app.infrastructure.tenant_scope import tenant_scope

        monkeypatch.setattr("app.db.SessionLocal", SessionLocal)
        tenant = int(actor["tenant_id"])
        with tenant_scope(tenant), SessionLocal.begin() as db:
            order = SalesOrder(order_no="REAPPROVAL-31", state="quote")
            db.add(order)
            db.flush()
            order_id = order.id
        params["verification"] = {
            "sales_order_state": {"order_id": order_id, "from": "quote", "to": "confirmed"}
        }
        click = gui.click

        def confirm_order(*args, **kwargs):
            click(*args, **kwargs)
            with tenant_scope(tenant), SessionLocal.begin() as db:
                db.get(SalesOrder, order_id).state = "confirmed"

        monkeypatch.setattr(gui, "click", confirm_order)

    waiting = request_desktop_effect(agent, actor, params)
    gui.image.putpixel((0, 0), (0, 0, 0))
    failed = agent.continue_run(
        waiting.run_id, approved_by="first", approved_step_id=waiting.steps[0].step_id
    )
    assert not gui.calls and failed is not None
    return agent, repo, actor, service, gui, failed


@pytest.mark.parametrize("moved_target", ["text", "visual", "visual_sales"], indirect=True)
def test_stale_grounded_click_revises_same_run_and_requires_distinct_approval(
    moved_target, monkeypatch
):
    published = []
    monkeypatch.setattr(
        "app.mod_sdk.neuro_bus_runtime.publish_neuro_event_runtime",
        lambda *args: published.append(args) or True,
    )

    agent, repo, actor, _, gui, failed = moved_target
    original = failed.steps[0]
    assert execution_result_proven_not_executed(original.output)
    assert original.output["retryable"] is False
    assert (failed.metadata.get("recovery") or {}).get("state") != "manual_reconciliation_required"
    (failure,) = build_redecomposition_context(failed)["failures"]
    hint = failure["desktop_reapproval"]
    assert failure["strategy"] == "redecompose"
    (input_step,) = original.params["steps"]
    expected_hint = {
        "status": "new_approval_required",
        "snapshot_id": original.output["recovery"]["snapshot_id"],
    }
    if input_step["action"] == "click_visual":
        expected_hint["candidate"] = {"x": 9, "y": 5}
        input_step = {**input_step, **hint["candidate"]}
    assert hint == expected_hint
    params = {
        **original.params,
        "snapshot_id": hint["snapshot_id"],
        "request_id": "after-layout-change",
        "steps": [input_step],
    }
    revision = PlanRevision.model_validate(
        {
            "base_version": 0,
            "goal_digest": goal_digest(failed),
            "reason": "Record moved to (9, 5); preview data:image/png;base64,private-preview",
            "replacements": {original.node_id: ["relocated_button"]},
            "output_sources": {original.node_id: "relocated_button"},
            "nodes": [
                {
                    "node_id": "relocated_button",
                    "tool_id": "desktop_automation",
                    "action": "computer_execute",
                    "params": params,
                    "risk": "high",
                    "idempotent": False,
                }
            ],
            "contracts": {
                "relocated_button": {
                    key: failed.metadata["plan"]["metadata"]["node_contracts"][original.node_id][
                        key
                    ]
                    for key in ("goal_refs", "acceptance", "output_schema")
                }
            },
        }
    )
    reserved = copy.deepcopy(failed)
    reserve_redecomposition_attempt(
        reserved,
        attempt_id="relocate",
        expected_version=0,
        proposal=revision.model_dump(mode="json"),
    )
    assert repo.save_if_unchanged(reserved, failed)
    reserved = repo.get(failed.run_id)
    revised = prepare_plan_revision(reserved, revision)
    assert repo.commit_plan_revision(revised, reserved)
    waiting = agent.execute_dispatched_run(failed.run_id)
    assert waiting and waiting.status == "waiting_user"
    assert len(waiting.tool_calls) == 1 and not gui.calls
    assert waiting.tool_calls[0].to_dict() == failed.tool_calls[0].to_dict()
    new_step = waiting.steps[-1]
    assert new_step.step_id != original.step_id and new_step.params == params
    agent.continue_run(failed.run_id, approved_by="old", approved_step_id=original.step_id)
    assert not gui.calls
    executed = agent.continue_run(
        failed.run_id, approved_by="reviewer", approved_step_id=new_step.step_id
    )
    assert executed and len(executed.tool_calls) == 2
    assert [call[:2] for call in gui.calls] == [("click", (9, 5))]
    from app.application.agent_orchestrator.run_knowledge import RunKnowledge

    RunKnowledge(repo)._propose_recovery_learning(executed)
    memory = recovery_learning_metadata(executed)
    if "verification" in params:
        assert executed.status == "completed"
        assert executed.steps[-1].output["verification"]["business_state_verified"] is True
        candidate = recovery_learning_candidate(executed)
        assert candidate["source"]["verified_replacement_call_ids"] == [
            executed.tool_calls[-1].call_id
        ]
        assert candidate["source"]["observed_outcome"] == "verified_local_effect"
        assert candidate["acceptance"] == "BLOCKED" and candidate["automatically_applied"] is False
        proposals = [
            payload["proposal"] for event, payload, _ in published if event == "evolution.reflect"
        ]
        assert proposals == [candidate]
    else:
        assert executed.metadata["recovery"]["state"] == "manual_reconciliation_required"
        with pytest.raises(RedecompositionBlocked) as rejection:
            recovery_learning_candidate(executed)
        assert rejection.value.code in {"recovery_outcome_unknown", "recovery_outcome_pending"}
        assert not any(event == "evolution.reflect" for event, *_ in published)
    durable = json.dumps([memory, published], sort_keys=True)
    for private in ("Record", "(9, 5)", "data:image", "private-preview", hint["snapshot_id"]):
        assert private not in durable


def test_stale_shape_without_original_receipt_or_current_binding_never_proves_zero_input(
    moved_target,
):
    _, _, actor, service, _, failed = moved_target
    step, call = failed.steps[0], failed.tool_calls[0]
    context = {**actor, "run_id": failed.run_id, "step_id": step.step_id, "call_id": call.call_id}
    owner = service._owner(context)
    path = service._path(owner, "effect", step.params["request_id"])
    record = service._read(path)
    raw = record["result"]
    claimed_preview = {**raw, "recovery": {**raw["recovery"], "data_url": "untrusted-preview"}}
    proof = attested_stale_desktop_result(step, claimed_preview, context)
    assert proof and proof["recovery"] == raw["recovery"] and "data_url" not in proof["recovery"]
    assert attested_stale_desktop_result(step, raw, {**context, "call_id": "another-call"}) is None
    for tampered in (
        {**raw, "may_have_executed": True},
        {**raw, "reconciliation_required": True},
        {**raw, "recovery": {**raw["recovery"], "snapshot_id": "other"}},
    ):
        assert attested_stale_desktop_result(step, tampered, context) is None
    for mismatch in (
        {},
        {**record, "state": "running"},
        {**record, "binding": {}},
        {**record, "fingerprint": "other"},
        {**record, "step_id": "other"},
        {**record, "result": {**raw, "outcome": "unknown"}},
    ):
        service._write(path, mismatch)
        assert attested_stale_desktop_result(step, raw, context) is None
        assert "desktop_reapproval" not in build_redecomposition_context(failed)["failures"][0]


@pytest.mark.parametrize("moved_target", ["uncertain_io"], indirect=True)
def test_unknown_transport_always_requires_reconciliation_even_with_stale_receipt(moved_target):
    _, _, actor, service, gui, failed = moved_target
    device_receipt = service.invoke("computer_result", {"request_id": "original"}, actor)
    assert device_receipt["status"] == "stale_observation" and not gui.calls
    assert not execution_result_proven_not_executed(failed.steps[0].output)
    assert "desktop_reapproval" not in build_redecomposition_context(failed)["failures"][0]
    assert failed.metadata["recovery"]["state"] == "manual_reconciliation_required"


@pytest.mark.parametrize("change", ["consumed", "expired"])
def test_planner_omits_stale_replacement_observation(moved_target, change):
    _, _, actor, service, _, failed = moved_target
    replacement = failed.steps[0].output["recovery"]["snapshot_id"]
    path = service._path(service._owner(actor), "observation", replacement)
    record = service._read(path)
    if change == "consumed":
        record["used_by"] = "another-effect"
    else:
        record["created_at"] = time.time() - 121
    service._write(path, record)
    assert "desktop_reapproval" not in build_redecomposition_context(failed)["failures"][0]
