"""One native NSSavePanel approval, scoped output artifact, and read-only replay."""

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.application.agent_orchestrator.artifact_files import artifact_path
from app.application.computer_use import ComputerUseService
from tests.fixtures.computer_use_runtime import agent_setup as agent_setup
from tests.fixtures.computer_use_runtime import request_desktop_effect
from tests.fixtures.computer_use_runtime import trusted_actor as trusted_actor

pytestmark = pytest.mark.skipif(
    sys.platform != "darwin" or os.environ.get("XCAGI_TEST_MACOS_AX_LIVE") != "1",
    reason="requires the authorized interactive macOS accessibility runner",
)


def test_approved_nssavepanel_publishes_the_requested_scoped_file(
    agent_setup, monkeypatch, tmp_path
):
    from app.utils.path_io.path_utils import get_app_data_dir

    agent, _, actor = agent_setup
    from app.desktop_automation import macos_save_panel

    original_save = macos_save_panel.save_to_slot

    def save_with_diagnostics(path, *args, **kwargs):
        try:
            return original_save(path, *args, **kwargs)
        except Exception as error:
            diagnostic = {"class": type(error).__name__, "owned_output_present": path.is_file()}
            if error.args and isinstance(error.args[0], str) and (
                error.args[0].startswith("AX") or error.args[0] == "AXPress outcome is unknown"
            ):
                diagnostic["stage"] = error.args[0]
            if isinstance(error, macos_save_panel.macos_ax.AXReadError) and type(error.code) is int:
                diagnostic["native_error"] = error.code
            elif len(error.args) > 1 and isinstance(error.args[1], int):
                diagnostic["native_error"] = error.args[1]
            print("native_save_fixture_diagnostic=" + json.dumps(diagnostic), flush=True)
            raise

    monkeypatch.setattr(macos_save_panel, "save_to_slot", save_with_diagnostics)
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
    folder = Path(get_app_data_dir()).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    marker = tmp_path / "save-panel.ready"
    program = Path(__file__).parent / "fixtures" / "macos_save_panel_window.py"
    process = subprocess.Popen([sys.executable, str(program), str(folder), str(marker)])
    service = ComputerUseService()
    try:
        deadline = time.monotonic() + 20
        reason = "fixture_starting"
        stable_hash, stable_since = None, 0.0
        while time.monotonic() < deadline:
            assert process.poll() is None
            if marker.is_file():
                expected_pid = int(marker.read_text(encoding="ascii"))
                observation = service.invoke("computer_observe", {"include_controls": True}, actor)
                controls = observation.get("native_controls") or {}
                reason = observation.get("code") or observation.get("status")
                if (
                    controls.get("source") == "ax"
                    and controls.get("native_save_panel") is True
                    and controls.get("process_id") == expected_pid
                    and type(controls.get("window_handle")) is int
                ):
                    if stable_hash != observation["sha256"]:
                        stable_hash, stable_since = observation["sha256"], time.monotonic()
                    elif time.monotonic() - stable_since >= 1.0:
                        break
                else:
                    stable_hash = None
            time.sleep(0.15)
        else:
            pytest.fail(f"Native Save panel observation unavailable: {reason}")
        if tuple(map(int, os.uname().release.split(".")[:2])) >= (24, 2):
            assert observation["capture_method"] == "screencapturekit"
        content = b"native dialog export\n"
        params = {
            "request_id": "native-mac-save-as",
            "target": "desktop",
            "snapshot_id": observation["snapshot_id"],
            "steps": [{"action": "type_output_path"}, {"action": "press", "keys": ["enter"]}],
            "verification": {
                "output_file": {
                    "name": "native.txt",
                    "sha256": hashlib.sha256(content).hexdigest(),
                    "size_bytes": len(content),
                }
            },
        }
        waiting = request_desktop_effect(agent, actor, params)
        run = agent.continue_run(
            waiting.run_id, approved_by="reviewer", approved_step_id=waiting.steps[0].step_id
        )
        receipt = service.invoke("computer_result", {"request_id": params["request_id"]}, actor)
        assert receipt.get("verified") is True and run.status == "completed", (
            run.status,
            receipt.get("error_code"),
            receipt.get("status"),
            receipt.get("steps_completed"),
            run.steps[0].output.get("error_code"),
        )
        (artifact,) = receipt["artifacts"]
        assert artifact["artifact_id"] in {item.artifact_id for item in run.artifacts}
        assert artifact_path(run.run_id, artifact["artifact_id"]).read_bytes() == content
        assert process.wait(timeout=6) == 0
        replay = service.invoke(
            "computer_execute",
            params,
            {**actor, "run_id": run.run_id, "step_id": waiting.steps[0].step_id},
        )
        assert replay["replayed"] and replay["artifacts"] == receipt["artifacts"]
    finally:
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=10)


def test_ordinary_native_window_cannot_receive_save_as_input(agent_setup, monkeypatch, tmp_path):
    agent, _, actor = agent_setup
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
    ready, effect = tmp_path / "window.ready", tmp_path / "effects"
    program = Path(__file__).parent / "fixtures" / "macos_controls_window.py"
    service = ComputerUseService()
    process = subprocess.Popen([sys.executable, str(program), str(effect), str(ready)])
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            assert process.poll() is None
            if ready.exists():
                fixture_pid = int(ready.read_text(encoding="ascii"))
                observation = service.invoke("computer_observe", {"include_controls": True}, actor)
                native = observation.get("native_controls") or {}
                if native.get("process_id") == fixture_pid and native.get("window_handle"):
                    break
            time.sleep(0.1)
        else:
            pytest.fail("Private ordinary window was unavailable")
        if tuple(map(int, os.uname().release.split(".")[:2])) >= (24, 2):
            assert observation["capture_method"] == "screencapturekit"
        assert native.get("native_save_panel") is not True
        params = {
            "request_id": "ordinary-window-save-as",
            "target": "desktop",
            "snapshot_id": observation["snapshot_id"],
            "steps": [{"action": "type_output_path"}, {"action": "press", "keys": ["enter"]}],
            "verification": {
                "output_file": {
                    "name": "result.txt",
                    "sha256": hashlib.sha256(b"x").hexdigest(),
                    "size_bytes": 1,
                }
            },
        }
        waiting = request_desktop_effect(agent, actor, params)
        run = agent.continue_run(
            waiting.run_id, approved_by="reviewer", approved_step_id=waiting.steps[0].step_id
        )
        assert run.status != "completed"
        assert run.steps[0].output["error_code"] == "computer_save_as_unsupported", run.steps[
            0
        ].output
        assert not effect.exists()
    finally:
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=10)
