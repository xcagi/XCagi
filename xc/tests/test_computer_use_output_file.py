"""Save As owns one new output in the original run and never accepts a host path."""

import hashlib
import os
from pathlib import Path

import pytest

from app.application import desktop_file_readback as files
from app.application.agent_orchestrator.artifact_files import artifact_path
from app.application.agent_orchestrator.result_verification import verify_step_result
from app.application.agent_orchestrator.task_background import task_execution_context
from app.application.computer_use import ComputerUseService
from app.desktop_automation import computer_desktop
from tests.fixtures.computer_use_runtime import agent_setup as agent_setup
from tests.fixtures.computer_use_runtime import request_desktop_effect
from tests.fixtures.computer_use_runtime import trusted_actor as trusted_actor
from tests.test_computer_use_desktop import FakeGui

DATA = b"approved desktop export\n"
DIGEST = hashlib.sha256(DATA).hexdigest()
CONDITION = {"name": "report.txt", "sha256": DIGEST, "size_bytes": len(DATA)}
STEPS = [{"action": "type_output_path"}, {"action": "press", "keys": ["enter"]}]


@pytest.mark.parametrize(
    "change",
    [
        {"name": "../report.txt"},
        {"name": "CON.txt"},
        {"name": "report.exe"},
        {"size_bytes": True},
        {"size_bytes": 0},
        {"size_bytes": 1024 * 1024 + 1},
        {"sha256": "unknown"},
        {"path": "/tmp/invoice.txt"},
    ],
)
def test_save_as_rejects_unbound_paths_and_unbounded_files(change):
    with pytest.raises(ValueError):
        files.output_file_condition(STEPS, {"output_file": {**CONDITION, **change}})


@pytest.mark.parametrize(
    "steps",
    [
        [{"action": "type_output_path"}],
        [{"action": "type_output_path", "path": "/elsewhere"}, STEPS[1]],
        [STEPS[0], {"action": "press", "keys": ["ctrl", "enter"]}],
    ],
)
def test_save_as_effect_is_limited_to_path_and_confirmation(steps):
    with pytest.raises(ValueError):
        files.output_file_condition(steps, {"output_file": CONDITION})


@pytest.mark.parametrize("case", ["occupied", "input_artifact", "symlink", "hardlink", "oversize"])
def test_slot_rejects_old_outputs_and_redirected_files(case, tmp_path, monkeypatch):
    monkeypatch.setattr(files.path_utils, "get_app_data_dir", lambda: str(tmp_path))
    monkeypatch.setattr(
        "app.application.agent_orchestrator.artifact_files.get_app_data_dir", lambda: str(tmp_path)
    )
    binding = {"scope": {"run_id": "run1"}, "input_sha256": DIGEST, "call_id": "call1"}
    slot = files.allocate_output_path(CONDITION, binding, "owner1")
    other = tmp_path / "unrelated.txt"
    other.write_bytes(DATA)
    if case == "input_artifact":
        existing = artifact_path("run1", "txt_" + DIGEST[:32])
        existing.parent.mkdir(parents=True)
        existing.write_bytes(DATA)
    elif case == "occupied":
        slot.touch()
    elif case == "symlink":
        try:
            slot.symlink_to(other)
        except OSError as exc:
            pytest.skip(f"symlink creation unavailable: {exc}")
    elif case == "hardlink":
        os.link(other, slot)
    else:
        slot.write_bytes(DATA * 2)
    if case in {"occupied", "input_artifact"}:
        with pytest.raises((ValueError, OSError)):
            files.allocate_output_path(CONDITION, binding, "owner1")
    else:
        receipt = files.finish_output_file(
            {
                "status": "needs_verification",
                "executed": True,
                "success": False,
                "verified": False,
                "steps_completed": 2,
            },
            CONDITION,
            slot,
            {},
            lambda: False,
        )
        assert not receipt["verified"] and "artifacts" not in receipt
    assert other.read_bytes() == DATA


@pytest.mark.parametrize(
    ("system", "supported"), [("Linux", True), ("Windows", True), ("Darwin", False)]
)
def test_save_dialog_contract_requires_a_supported_full_path_field(monkeypatch, system, supported):
    monkeypatch.setattr(files.platform, "system", lambda: system)
    assert files.supports_native_save_as() is supported


def test_approved_save_as_publishes_only_a_fresh_verified_file(agent_setup, monkeypatch):
    agent, _, actor = agent_setup
    monkeypatch.setattr(files, "supports_native_save_as", lambda: True)
    gui = FakeGui()
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
    monkeypatch.setenv("DISPLAY", ":fixture")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(computer_desktop, "_capture_allowed", lambda: None)
    monkeypatch.setattr(computer_desktop.MacDriver, "accessibility_trusted", lambda _: True)
    monkeypatch.setattr(
        ComputerUseService,
        "_desktop",
        staticmethod(lambda: computer_desktop.PyAutoGuiComputer(gui=gui)),
    )
    entered = []
    original_write, original_press = gui.write, gui.press

    def enter_path(text, **kwargs):
        original_write(text, **kwargs)
        entered.append(Path(text))

    def confirm_save(key):
        original_press(key)
        assert key == "enter" and len(entered) == 1
        with entered[0].open("xb") as stream:
            stream.write(DATA)

    monkeypatch.setattr(gui, "write", enter_path)
    monkeypatch.setattr(gui, "press", confirm_save)
    service = ComputerUseService()
    snapshot = service.invoke("computer_observe", {}, actor)
    params = {
        "target": "desktop",
        "request_id": "save-as",
        "steps": STEPS,
        "snapshot_id": snapshot["snapshot_id"],
        "verification": {"output_file": CONDITION},
    }
    waiting = request_desktop_effect(agent, actor, params)
    assert not entered
    run = agent.continue_run(
        waiting.run_id, approved_by="reviewer", approved_step_id=waiting.steps[0].step_id
    )
    step, call = run.steps[0], run.tool_calls[0]
    assert run.status == "completed", (step.output, run.error)
    artifact = step.output["artifacts"][0]
    assert artifact["artifact_id"] in {item.artifact_id for item in run.artifacts}
    target = artifact_path(run.run_id, artifact["artifact_id"])
    assert target != entered[0] and target.read_bytes() == DATA
    assert artifact["metadata"]["call_id"] == call.call_id
    context = {
        **actor,
        **task_execution_context(run, step),
        "run_id": run.run_id,
        "step_id": step.step_id,
    }
    assert verify_step_result(run=run, step=step, call=call, context=context)["accepted"]
    replay = service.invoke("computer_execute", params, context)
    assert replay["replayed"] is True and len(entered) == 1
    target.write_bytes(b"changed")
    assert not verify_step_result(run=run, step=step, call=call, context=context)["accepted"]
