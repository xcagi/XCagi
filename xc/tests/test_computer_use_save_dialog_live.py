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


def _windows_dialog_state(pid, title):
    import win32gui
    import win32process

    handle = win32gui.GetForegroundWindow()
    if not handle:
        return (False, False, 0)
    foreground_pid = win32process.GetWindowThreadProcessId(handle)[1]
    return (foreground_pid == pid, win32gui.GetWindowText(handle) == title, handle)


def _wait_for_dialog_paint(process, title, handle, deadline):
    from PIL import ImageGrab

    previous = None
    stable_since = None
    while time.monotonic() < deadline:
        assert process.poll() is None, "Save As dialog exited while painting"
        assert _windows_dialog_state(process.pid, title) == (True, True, handle), (
            "Save As dialog lost focus while painting"
        )
        with ImageGrab.grab() as frame:
            current = (frame.size, hashlib.sha256(frame.tobytes()).digest())
        now = time.monotonic()
        if current != previous:
            previous, stable_since = current, now
        elif stable_since is not None and now - stable_since >= 1.0 and now < deadline:
            return
        time.sleep(0.1)
    raise AssertionError("Save As dialog did not finish painting before observation")


def _start_dialog(directory, marker, title):
    fixtures = Path(__file__).parent / "fixtures"
    if sys.platform == "win32":
        script = (fixtures / "windows_save_dialog_live.ps1").read_text(encoding="utf-8")
        # The first observation creates a receipt under the app data root.
        # Keep the file list independent of those writes until approval.
        initial = marker.parent / "empty-dialog-folder"
        initial.mkdir()
        # A direct STA process owns the visible WPF window and its system Save As dialog.
        # The Windows venv python.exe can be a redirector whose PID is not Tk's GUI PID.
        return subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-STA", "-Command", script],
            env={
                **os.environ,
                "XCAGI_SAVE_DIALOG_TITLE": title,
                "XCAGI_SAVE_DIALOG_INITIAL": str(initial),
                "XCAGI_SAVE_DIALOG_ROOT": str(directory),
                "XCAGI_SAVE_DIALOG_READY": str(marker),
            },
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    return subprocess.Popen(
        [
            sys.executable,
            str(fixtures / "computer_save_dialog.py"),
            str(directory),
            str(marker),
            title,
        ]
    )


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
    service = ComputerUseService()
    process = _start_dialog(private_root, marker, title)
    previous_blink = None
    try:
        if sys.platform == "win32":
            api = ctypes.windll.user32
            previous_blink = api.GetCaretBlinkTime()
            assert api.SetCaretBlinkTime(0xFFFFFFFF)
        deadline = time.monotonic() + 15
        while True:
            ready = marker.exists()
            state = _windows_dialog_state(process.pid, title) if sys.platform == "win32" else None
            if ready and (state is None or all(state[:2])):
                break
            assert process.poll() is None and time.monotonic() < deadline, (
                "Save As dialog did not focus",
                ready,
                state[:2] if state else None,
                process.returncode,
            )
            time.sleep(0.05)
        if state is not None:
            import win32api
            import win32gui

            left, top, _, _ = win32gui.GetWindowRect(state[2])
            win32api.SetCursorPos((left + 40, top + 12))
            _wait_for_dialog_paint(process, title, state[2], deadline)
        else:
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
