"""An approved desktop input and a scoped SQL state change need separate evidence."""

from __future__ import annotations

import pytest

from app.application.agent_orchestrator.result_verification import verify_step_result
from app.application.agent_orchestrator.task_background import task_execution_context
from app.application.computer_use import ComputerUseService
from app.application.desktop_sales_readback import finish_sales_readback, sales_transition
from app.db.models import SalesOrder
from app.desktop_automation import computer_desktop
from app.infrastructure.tenant_scope import tenant_scope
from tests.fixtures.computer_use_runtime import agent_setup as agent_setup
from tests.fixtures.computer_use_runtime import request_desktop_effect
from tests.fixtures.computer_use_runtime import trusted_actor as trusted_actor
from tests.test_computer_use_desktop import FakeGui


@pytest.mark.parametrize(
    "condition",
    [
        {"order_id": True, "from": "quote", "to": "confirmed"},
        {"order_id": 2**63, "from": "quote", "to": "confirmed"},
        {"order_id": 1, "from": "confirmed", "to": "confirmed"},
        {"order_id": 1, "from": "quote", "to": "paid"},
        {"order_id": 1, "from": "quote", "to": "confirmed", "tenant_id": 9},
    ],
)
def test_sales_assertion_is_one_concrete_order_and_two_distinct_states(condition):
    with pytest.raises(ValueError):
        sales_transition({"sales_order_state": condition})


def test_desktop_adapter_cannot_confirm_a_ledger_result():
    claimed = {
        "status": "verified",
        "success": True,
        "verified": True,
        "executed": True,
        "steps_completed": 1,
        "verification": {"business_state_verified": True},
    }
    result = finish_sales_readback(claimed, {}, {}, 0.0, 1, lambda: False)
    assert result["status"] == "outcome_unknown" and result["verified"] is False
    assert not result["verification"]


@pytest.mark.parametrize(
    "scenario", ["match", "pixel_only", "already_confirmed", "foreign", "partial"]
)
def test_approved_desktop_input_needs_the_scoped_committed_sales_state(
    agent_setup, monkeypatch, scenario
):
    from app.db.session import SessionLocal

    agent, _, actor = agent_setup
    monkeypatch.setattr("app.db.SessionLocal", SessionLocal)
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
    monkeypatch.setenv("DISPLAY", ":fixture")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(computer_desktop, "_capture_allowed", lambda: None)
    monkeypatch.setattr(computer_desktop.MacDriver, "accessibility_trusted", lambda _: True)
    tenant = int(actor["tenant_id"]) + int(scenario == "foreign")
    with tenant_scope(tenant), SessionLocal.begin() as db:
        order = SalesOrder(
            order_no="DESKTOP-42", state="confirmed" if scenario == "already_confirmed" else "quote"
        )
        db.add(order)
        db.flush()
        order_id = order.id

    gui = FakeGui()
    desktop = computer_desktop.PyAutoGuiComputer(gui=gui)
    monkeypatch.setattr(ComputerUseService, "_desktop", staticmethod(lambda: desktop))
    click = gui.click

    def click_order(*args, **kwargs):
        click(*args, **kwargs)
        if scenario in {"match", "partial"}:
            with tenant_scope(tenant), SessionLocal.begin() as db:
                db.get(SalesOrder, order_id).state = "confirmed"
        if scenario == "partial":
            raise OSError("input completion uncertain")

    monkeypatch.setattr(gui, "click", click_order)
    service = ComputerUseService()
    observation = service.invoke("computer_observe", {}, actor)
    params = {
        "request_id": "approve-sales-transition",
        "target": "desktop",
        "snapshot_id": observation["snapshot_id"],
        "steps": [{"action": "click", "x": 1, "y": 2}],
        "verification": {
            "sales_order_state": {"order_id": order_id, "from": "quote", "to": "confirmed"}
        },
    }
    waiting = request_desktop_effect(agent, actor, params)
    assert not gui.calls
    run = agent.continue_run(
        waiting.run_id, approved_by="reviewer", approved_step_id=waiting.steps[0].step_id
    )
    assert [action for action, *_ in gui.calls] == (
        [] if scenario in {"already_confirmed", "foreign"} else ["click"]
    ), run.steps[0].output
    assert (run.status == "completed") is (scenario == "match"), run.steps[0].output
    if scenario == "match":
        step, call = run.steps[0], run.tool_calls[0]
        assert step.output["verification"]["business_state_verified"]
        assert not step.output["verification"]["business_effect_verified"]
        context = {
            **actor,
            **task_execution_context(run, step),
            "run_id": run.run_id,
            "step_id": step.step_id,
        }
        report = verify_step_result(run=run, step=step, call=call, context=context)
        assert report["accepted"], report
        assert report["checks"][0]["evidence"]["current_state_verified"]
        with tenant_scope(tenant), SessionLocal.begin() as db:
            db.get(SalesOrder, order_id).state = "cancel"
        assert not verify_step_result(run=run, step=step, call=call, context=context)["accepted"]
        replay = service.invoke("computer_result", {"request_id": params["request_id"]}, actor)
        assert replay["replayed"] and replay["verification"]["after"] == "confirmed"
        from app.db.models.permission import Role

        with SessionLocal.begin() as db:
            db.query(Role).filter_by(name="admin").one().permissions = []
        denied = service.invoke("computer_result", {"request_id": params["request_id"]}, actor)
        assert denied["error_code"] == "computer_permission_denied"
        assert "verification" not in denied
        assert len(gui.calls) == 1
