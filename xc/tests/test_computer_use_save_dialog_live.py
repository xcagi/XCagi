"""Direct keyboard input into a real Windows common dialog or X11 Tk Save As dialog."""

import ctypes
import hashlib
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from app.application.agent_orchestrator.artifact_files import artifact_path
from app.application.computer_use import ComputerUseService
from tests.fixtures.computer_use_runtime import agent_setup as agent_setup
from tests.fixtures.computer_use_runtime import request_desktop_effect
from tests.fixtures.computer_use_runtime import trusted_actor as trusted_actor

pytestmark = pytest.mark.skipif(
    not (
        (sys.platform == "win32" and os.environ.get("XCAGI_TEST_WINDOWS_UIA_LIVE") == "1")
        or (
            sys.platform.startswith("linux")
            and os.environ.get("XCAGI_COMPUTER_USE_X11_LIVE") == "1"
        )
    ),
    reason="requires the isolated interactive desktop acceptance runner",
)


def _windows_dialog_foreground(pid, title):
    from ctypes import wintypes

    api = ctypes.windll.user32
    api.GetForegroundWindow.restype = wintypes.HWND
    handle = api.GetForegroundWindow()
    if not handle:
        return False
    owner = wintypes.DWORD()
    api.GetWindowThreadProcessId(wintypes.HWND(handle), ctypes.byref(owner))
    caption = ctypes.create_unicode_buffer(256)
    api.GetWindowTextW(wintypes.HWND(handle), caption, len(caption))
    return owner.value == pid and caption.value == title


def test_native_save_dialog_delivers_once_in_the_original_run(agent_setup, monkeypatch, tmp_path):
    from app.utils.path_io.path_utils import get_app_data_dir

    if sys.platform != "win32":
        from tests.test_computer_use_x11_live import _require_xvfb

        _require_xvfb()
    agent, _, actor = agent_setup
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
    private_root = Path(get_app_data_dir()).resolve()
    marker = tmp_path / "dialog.ready"
    title = "XCAGI Save " + uuid.uuid4().hex[:12]
    command = [
        sys.executable,
        str(Path(__file__).parent / "fixtures/computer_save_dialog.py"),
        str(private_root),
        str(marker),
        title,
    ]
    service = ComputerUseService()
    process = subprocess.Popen(command)
    previous_blink = None
    try:
        if sys.platform == "win32":
            api = ctypes.windll.user32
            previous_blink = api.GetCaretBlinkTime()
            assert api.SetCaretBlinkTime(0xFFFFFFFF)
        deadline = time.monotonic() + 15
        while not (
            _windows_dialog_foreground(process.pid, title)
            if sys.platform == "win32"
            else marker.exists()
        ):
            assert process.poll() is None and time.monotonic() < deadline, (
                "Save As dialog did not focus"
            )
            time.sleep(0.05)
        # Allow the native dialog to finish painting before freezing the approved snapshot.
        time.sleep(0.4)
        observed = service.invoke("computer_observe", {}, actor)
        assert observed.get("success"), observed.get("error_code")
        content = b"native dialog export\n"
        params = {
            "request_id": "native-save-dialog",
            "target": "desktop",
            "snapshot_id": observed["snapshot_id"],
            "steps": [{"action": "type_output_path"}, {"action": "press", "keys": ["enter"]}],
            "verification": {
                "output_file": {
                    "name": "native-export.txt",
                    "size_bytes": len(content),
                    "sha256": hashlib.sha256(content).hexdigest(),
                }
            },
        }
        waiting = request_desktop_effect(agent, actor, params)
        run = agent.continue_run(
            waiting.run_id, approved_by="reviewer", approved_step_id=waiting.steps[0].step_id
        )
        receipt = service.invoke("computer_result", {"request_id": params["request_id"]}, actor)
        assert run.status == "completed" and receipt["verified"], (
            run.error,
            receipt.get("error_code"),
            receipt.get("status"),
        )
        artifact = receipt["artifacts"][0]
        assert artifact["artifact_id"] in {item.artifact_id for item in run.artifacts}
        assert artifact_path(run.run_id, artifact["artifact_id"]).read_bytes() == content
        assert process.wait(timeout=10) == 0
        replay = service.invoke(
            "computer_execute",
            params,
            {**actor, "run_id": run.run_id, "step_id": waiting.steps[0].step_id},
        )
        assert replay["replayed"] is True and replay["artifacts"] == receipt["artifacts"]
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=10)
        if previous_blink is not None:
            ctypes.windll.user32.SetCaretBlinkTime(previous_blink)
