"""Physical clicks on a private Xvfb display, using product OCR, approval and receipts."""

from __future__ import annotations

import importlib
import os
import re
import time
import warnings
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from app.application.computer_use import ComputerUseService
from tests.fixtures.computer_use_runtime import (
    agent_setup as agent_setup,
)
from tests.fixtures.computer_use_runtime import (
    request_desktop_effect,
)
from tests.fixtures.computer_use_runtime import (
    trusted_actor as trusted_actor,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("XCAGI_COMPUTER_USE_X11_LIVE") != "1",
    reason="requires an explicitly enabled private xvfb-run session",
)


def _require_xvfb():
    # Never send input to a developer's normal X11 session, even if opt-in is set.
    display = os.environ["DISPLAY"]
    assert re.fullmatch(r":[0-9]+", display)
    pid = int(Path(f"/tmp/.X{display[1:]}-lock").read_text())
    command = Path(f"/proc/{pid}/cmdline").read_bytes().decode().split("\0")
    assert Path(command[0]).name == "Xvfb" and display in command
    assert command[command.index("-auth") + 1] == os.environ["XAUTHORITY"]
    assert not os.environ.get("WAYLAND_DISPLAY")


@pytest.fixture
def form(tmp_path):
    _require_xvfb()
    # Import the real X11 backend directly so dependency failures retain their traceback.
    # PyAutoGUI 0.9.54's Escape key literal and its dependency probes warn on Python 3.12.
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "default",
            r"invalid escape sequence '\\e'",
            SyntaxWarning,
            r".*pyautogui[./]_pyautogui_x11",
            284,
        )
        warnings.filterwarnings(
            "default",
            r"unclosed file <_io\.BufferedReader",
            ResourceWarning,
            r"^(Xlib\.xauth|pyscreeze|mouseinfo)$",
        )
        importlib.import_module("pyautogui")

    import tkinter as tk

    root = tk.Tk()
    try:
        root.overrideredirect(True)
        root.geometry("710x390+40+40")
        root.configure(background="white")
        log = tmp_path / "saved-actions.txt"

        def record(action):
            with log.open("a", encoding="utf-8") as stream:
                print(action, file=stream)

        options = {"font": ("DejaVu Sans", 32), "bg": "white", "fg": "black", "relief": "flat"}
        save = tk.Button(root, text="Save", command=lambda: record("save"), **options)
        cancel = tk.Button(root, text="Cancel", command=lambda: record("cancel"), **options)
        save.place(x=25, y=35, width=220, height=80)
        cancel.place(x=370, y=240, width=220, height=80)
        root.update()

        def effects():
            root.update()
            return log.read_text(encoding="utf-8").splitlines() if log.exists() else []

        yield root, save, cancel, effects
    finally:
        root.destroy()


def test_approved_text_click_reobserves_moved_button_and_refuses_duplicate(
    form, agent_setup, monkeypatch
):
    root, save, cancel, effects = form
    agent, _, actor = agent_setup
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
    service = ComputerUseService()

    def observe(status):
        observed = service.invoke("computer_observe", {"grounding_query": "Save"}, actor)
        assert observed.get("success"), observed.get("code") or observed.get("error_code")
        grounding = observed["grounding"]
        assert (grounding["source"], grounding["status"]) == ("local_ocr", status)
        return observed["snapshot_id"]

    def request(request_id, snapshot_id):
        params = {
            "request_id": request_id,
            "target": "desktop",
            "snapshot_id": snapshot_id,
            "steps": [{"action": "click_text", "text": "Save"}],
        }
        return params, request_desktop_effect(agent, actor, params)

    def approve(params, waiting):
        agent.continue_run(
            waiting.run_id, approved_by="reviewer", approved_step_id=waiting.steps[0].step_id
        )
        return service.invoke("computer_result", {"request_id": params["request_id"]}, actor)

    old_params, old_run = request("old-layout", observe("candidate"))
    save.place_configure(x=370, y=240)
    cancel.place_configure(x=25, y=35)
    root.update()
    stale = approve(old_params, old_run)
    assert stale.get("error_code") == "stale_observation"
    assert stale["steps_completed"] == 0 and effects() == []

    assert stale["recovery"]["status"] == "new_approval_required"
    fresh_id = stale["recovery"]["snapshot_id"]
    assert fresh_id != old_params["snapshot_id"]
    params, waiting = request("new-layout", fresh_id)
    assert effects() == []
    clicked = approve(params, waiting)
    assert clicked["executed"] and clicked["steps_completed"] == 1
    assert clicked["verified"] is False
    assert effects() == ["save"]
    replay = service.invoke(
        "computer_execute",
        params,
        {**actor, "run_id": waiting.run_id, "step_id": waiting.steps[0].step_id},
    )
    assert replay["replayed"] and effects() == ["save"]

    cancel.configure(text="Save")
    root.update()
    ambiguous_params, ambiguous_run = request("duplicate-label", observe("ambiguous"))
    refused = approve(ambiguous_params, ambiguous_run)
    assert refused.get("executed") is False and refused["steps_completed"] == 0
    assert effects() == ["save"]


def test_approved_click_confirms_only_the_requested_sales_order(form, agent_setup, monkeypatch):
    from app import db as host_db
    from app.application.sales_lifecycle_service import SalesLifecycleService
    from app.db.models.sales import SalesOrder
    from app.infrastructure.tenant_scope import tenant_scope

    root, save, _, _ = form
    agent, _, actor = agent_setup
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
    # All observations and GUI effects use the test account's real, private database.
    tenant = int(actor["tenant_id"])
    factory = host_db.HostSessionLocal
    monkeypatch.setattr(host_db, "SessionLocal", factory)
    with tenant_scope(tenant), factory.begin() as session:
        order = SalesOrder(tenant_id=tenant, order_no="X11-target", state="quote")
        other = SalesOrder(tenant_id=tenant, order_no="X11-untouched", state="quote")
        session.add_all([order, other])
        session.flush()
        order_id, other_id = order.id, other.id

    clicks = []

    def confirm_order():
        with tenant_scope(tenant), factory.begin() as session:
            SalesLifecycleService(session, tenant_id=tenant).confirm(order_id)
        clicks.append(order_id)

    save.configure(command=confirm_order)
    root.update()
    service = ComputerUseService()
    observation = service.invoke("computer_observe", {"grounding_query": "Save"}, actor)
    assert observation["grounding"]["status"] == "candidate"
    params = {
        "request_id": "confirm-x11-order",
        "target": "desktop",
        "snapshot_id": observation["snapshot_id"],
        "steps": [{"action": "click_text", "text": "Save"}],
        "verification": {
            "sales_order_state": {"order_id": order_id, "from": "quote", "to": "confirmed"}
        },
    }
    waiting = request_desktop_effect(agent, actor, params)
    assert not clicks
    step_id = waiting.steps[0].step_id
    # Tk must pump real X11 events while the worker performs the click and SQL readback.
    with ThreadPoolExecutor(max_workers=1) as executor:
        approval = executor.submit(
            agent.continue_run, waiting.run_id, approved_by="reviewer", approved_step_id=step_id
        )
        deadline = time.monotonic() + 120
        while not approval.done() and time.monotonic() < deadline:
            root.update()
            time.sleep(0.005)
        completed = approval.result(timeout=1)
    assert completed.status == "completed", completed.error
    receipt = service.invoke("computer_result", {"request_id": params["request_id"]}, actor)
    assert receipt["executed"] and receipt["verified"]
    assert receipt["verification"]["business_state_verified"] is True
    assert receipt["verification"]["business_effect_verified"] is False
    with tenant_scope(tenant), factory() as session:
        assert session.get(SalesOrder, order_id).state == "confirmed"
        assert session.get(SalesOrder, other_id).state == "quote"
    replay = service.invoke(
        "computer_execute", params, {**actor, "run_id": waiting.run_id, "step_id": step_id}
    )
    root.update()
    assert replay["replayed"] and clicks == [order_id]
