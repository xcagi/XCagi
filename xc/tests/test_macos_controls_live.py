"""Real AX observation, approved button press and effect-file readback on an isolated Mac."""

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.fixtures.computer_use_runtime import agent_setup as agent_setup
from tests.fixtures.computer_use_runtime import request_desktop_effect
from tests.fixtures.computer_use_runtime import trusted_actor as trusted_actor

pytestmark = pytest.mark.skipif(
    sys.platform != "darwin" or os.environ.get("XCAGI_TEST_MACOS_AX_LIVE") != "1",
    reason="requires an isolated logged-in Mac with Accessibility and Screen Recording granted",
)


def test_macos_approved_ax_button_writes_exactly_one_effect(agent_setup, tmp_path, monkeypatch):
    from AppKit import NSWorkspace
    from Quartz import CGPreflightScreenCaptureAccess

    from app.application.computer_use import ComputerUseService
    from app.desktop_automation.drivers import MacDriver

    assert MacDriver().accessibility_trusted(), "AX permission must be granted to this runner"
    assert CGPreflightScreenCaptureAccess(), "Screen Recording must be granted to this runner"
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
    agent, _, actor = agent_setup
    effect = tmp_path / "button-effect"
    fixture = Path(__file__).parent / "fixtures" / "macos_controls_window.py"
    service = ComputerUseService()
    with subprocess.Popen([sys.executable, str(fixture), str(effect)]) as process:
        try:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                assert process.poll() is None, "AppKit fixture exited before observation"
                front = NSWorkspace.sharedWorkspace().frontmostApplication()
                if front is not None and front.processIdentifier() == process.pid:
                    result = service.invoke(
                        "computer_observe",
                        {
                            "include_controls": True,
                            "grounding_query": "Record test click",
                        },
                        actor,
                    )
                    if result.get("native_controls", {}).get("process_id") == process.pid:
                        break
                time.sleep(0.1)
            else:
                pytest.fail("could not observe the focused private AppKit window")
            assert (
                result["grounding"]["source"] == "ax"
                and result["grounding"]["status"] == "candidate"
            )
            assert result["grounding"]["candidates"][0]["automation_id"] == "RecordTestClick"
            request_id = result["snapshot_id"]
            waiting = request_desktop_effect(
                agent,
                actor,
                {
                    "request_id": request_id,
                    "target": "desktop",
                    "snapshot_id": request_id,
                    "steps": [{"action": "click_text", "text": "Record test click"}],
                },
            )
            assert not effect.exists()
            for _ in range(2):
                agent.continue_run(
                    waiting.run_id,
                    approved_by="reviewer",
                    approved_step_id=waiting.steps[0].step_id,
                )
                receipt = service.invoke("computer_result", {"request_id": request_id}, actor)
                assert receipt["steps_completed"] == 1 and receipt["status"] == "needs_verification"
            deadline = time.monotonic() + 4
            while not effect.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            assert effect.read_text(encoding="utf-8").splitlines() == ["pressed"]
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
