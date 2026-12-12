"""Opt-in acceptance on an isolated interactive Windows desktop with a real WPF process."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.fixtures.computer_use_runtime import agent_setup as agent_setup
from tests.fixtures.computer_use_runtime import request_desktop_effect
from tests.fixtures.computer_use_runtime import trusted_actor as trusted_actor

pytestmark = [
    pytest.mark.skipif(
        sys.platform != "win32" or os.environ.get("XCAGI_TEST_WINDOWS_UIA_LIVE") != "1",
        reason="set XCAGI_TEST_WINDOWS_UIA_LIVE=1 on an isolated interactive Windows desktop",
    ),
    # pywin32 initializes COM on import. pywinauto 0.6.9 announces the
    # existing apartment rather than failing; keep those notices visible.
    pytest.mark.filterwarnings(
        r"default:^(Revert to STA COM threading mode|Apply externally defined coinit_flags. [02])$:UserWarning:pywinauto$"
    ),
    # Python 3.12 reports pywinauto 0.6.9's legacy string escapes during
    # compilation. For compiler warnings the module key is the source path.
    pytest.mark.filterwarnings(
        r"default:^invalid escape sequence:SyntaxWarning:.*[\\/]site-packages[\\/]pywinauto[\\/]"
    ),
]
LABEL = "Record test click"


def _wait(predicate, process):
    deadline = time.monotonic() + 15
    while not (value := predicate()):
        assert process.poll() is None, "WPF test process exited unexpectedly"
        assert time.monotonic() < deadline, "WPF test window did not reach the requested state"
        time.sleep(0.05)
    return value


@pytest.fixture
def native_window(tmp_path):
    import win32api
    import win32gui
    import win32process

    fixture = Path(__file__).parent / "fixtures" / "windows_controls_live.ps1"
    env = {
        **os.environ,
        **{
            f"XCAGI_UIA_{k.upper()}": str(tmp_path / k)
            for k in ("ready", "effect", "change", "changed")
        },
    }
    # Feed the checked-in script through -Command as in the original UIA smoke test.
    with subprocess.Popen(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-STA",
            "-Command",
            fixture.read_text(),
        ],
        env=env,
        creationflags=subprocess.CREATE_NO_WINDOW,
    ) as process:
        try:

            def foreground(state):
                path = tmp_path / state

                def focused():
                    if not path.exists():
                        return None
                    handle = int(path.read_text(encoding="utf-8-sig"))
                    if (
                        win32gui.GetForegroundWindow() == handle
                        and win32process.GetWindowThreadProcessId(handle)[1] == process.pid
                    ):
                        return handle
                    return None

                return _wait(focused, process)

            handle = foreground("ready")
            left, top, _, _ = win32gui.GetWindowRect(handle)
            # An idle runner may start with the pointer on a PyAutoGUI fail-safe corner.
            win32api.SetCursorPos((left + 15, top + 45))

            def change(kind):
                signal = tmp_path / "command.tmp"
                signal.write_text(kind, encoding="ascii")
                signal.replace(tmp_path / "change")
                return foreground("changed")

            yield handle, process, change
        finally:
            if process.poll() is None:
                process.kill()


def test_native_button_invokes_only_the_observed_fixture_window(
    native_window, tmp_path, monkeypatch
):
    from app.desktop_automation import windows_controls
    from app.desktop_automation.windows_controls import (
        inspect_window_controls,
        invoke_observed_button,
    )

    handle, process, _ = native_window
    # This fixture holds only test data. Let a real provider exception report
    # its original failing stage instead of the public "unavailable" fallback.
    with monkeypatch.context() as diagnostics:
        diagnostics.setattr(windows_controls, "BOUNDARY_ERRORS", ())
        observed = inspect_window_controls()
    assert observed and (observed["window_handle"], observed["process_id"]) == (handle, process.pid)
    buttons = [c for c in observed["controls"] if c["automation_id"] == "RecordTestClick"]
    assert len(buttons) == 1 and buttons[0]["control_type"] == "Button"
    effect = tmp_path / "effect"
    assert not invoke_observed_button(
        handle, process.pid, "RecordTestClick", before_invoke=lambda: False
    )
    assert not effect.exists()
    assert invoke_observed_button(
        handle, process.pid, "RecordTestClick", before_invoke=lambda: True
    )
    _wait(effect.exists, process)
    assert effect.read_text().splitlines() == ["original"]


@pytest.mark.parametrize("change_kind", ["move", "duplicate", "other-window"])
def test_grounded_button_requires_fresh_approval_after_ui_change(
    native_window, agent_setup, tmp_path, monkeypatch, change_kind
):
    from app.application.computer_use import ComputerUseService

    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
    agent, _, actor = agent_setup
    service = ComputerUseService()
    handle, process, change = native_window
    effect = tmp_path / "effect"

    def observe(expected_handle, previous_sha=None):
        def read_stable_screen():
            observation = service.invoke("computer_observe", {"grounding_query": LABEL}, actor)
            if observation.get("code") == "stale_observation" or (
                previous_sha is not None and observation.get("sha256") == previous_sha
            ):
                return None
            return observation

        observation = _wait(read_stable_screen, process)
        assert observation["success"], observation.get("code", observation.get("error_code"))
        controls = observation["native_controls"]
        assert (controls["window_handle"], controls["process_id"]) == (expected_handle, process.pid)
        assert observation["grounding"]["source"] == "uia"
        return observation

    def request(observation):
        snapshot_id = observation["snapshot_id"]
        params = {
            "request_id": snapshot_id,
            "target": "desktop",
            "snapshot_id": snapshot_id,
            "steps": [{"action": "click_text", "text": LABEL}],
        }
        waiting = request_desktop_effect(agent, actor, params)
        assert not effect.exists()
        return waiting

    def approve(waiting, snapshot):
        step = waiting.steps[0]
        result = agent.continue_run(
            waiting.run_id, approved_by="reviewer", approved_step_id=step.step_id
        )
        assert result is not None and result.run_id == waiting.run_id
        return service.invoke("computer_result", {"request_id": snapshot["snapshot_id"]}, actor)

    original = observe(handle)
    assert original["grounding"]["status"] == "candidate"
    waiting = request(original)
    changed_handle = change(change_kind)
    # UIA focus and layout can precede the compositor's first changed frame.
    # Keep the existing bounded wait and every original identity/rejection check.
    changed = observe(changed_handle, previous_sha=original["sha256"])
    assert changed["sha256"] != original["sha256"]
    rejected = approve(waiting, original)
    assert rejected["executed"] is False and rejected["steps_completed"] == 0
    assert not effect.exists()
    if change_kind == "other-window":
        assert rejected["code"] == "control_unavailable" and "recovery" not in rejected
        assert changed_handle != handle
        assert changed["grounding"]["status"] == "candidate"
        return
    assert changed_handle == handle
    if change_kind == "duplicate":
        assert rejected["code"] == "control_unavailable" and "recovery" not in rejected
        assert changed["grounding"]["status"] == "ambiguous"
        refused = approve(request(changed), changed)
        assert refused["executed"] is False and refused["steps_completed"] == 0
        assert not effect.exists()
        return
    assert changed["grounding"]["status"] == "candidate"
    (old_button,) = original["grounding"]["candidates"]
    (new_button,) = changed["grounding"]["candidates"]
    assert old_button["automation_id"] == new_button["automation_id"] == "RecordTestClick"
    assert old_button["bounds"] != new_button["bounds"]
    assert rejected["status"] == "stale_observation"
    recovery = rejected["recovery"]
    assert recovery["status"] == "new_approval_required"
    assert recovery["snapshot_id"] not in {original["snapshot_id"], changed["snapshot_id"]}
    fresh = request(recovery)
    receipt = approve(fresh, recovery)
    assert receipt["status"] == "needs_verification" and receipt["steps_completed"] == 1
    # Independently read the original application's durable side effect.
    _wait(effect.exists, process)
    assert effect.read_text().splitlines() == ["original"]
    assert approve(fresh, recovery)["replayed"] is True
    assert effect.read_text().splitlines() == ["original"]
