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
from tests.fixtures.macos_capture_session import start_private_capture as start_private_capture

pytestmark = pytest.mark.skipif(
    sys.platform != "darwin" or os.environ.get("XCAGI_TEST_MACOS_AX_LIVE") != "1",
    reason="requires an isolated logged-in Mac with Accessibility and Screen Recording granted",
)


def test_macos_approved_ax_button_writes_exactly_one_effect(
    agent_setup, tmp_path, monkeypatch, start_private_capture
):
    from Quartz import CGPreflightScreenCaptureAccess

    from app.application.computer_use import ComputerUseService
    from app.desktop_automation import macos_ax
    from app.desktop_automation.drivers import MacDriver

    assert MacDriver().accessibility_trusted(), "AX permission must be granted to this runner"
    assert CGPreflightScreenCaptureAccess(), "Screen Recording must be granted to this runner"
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
    agent, _, actor = agent_setup
    effect = tmp_path / "button-effect"
    fixture = Path(__file__).parent / "fixtures" / "macos_controls_window.py"
    service = ComputerUseService()
    ready = tmp_path / "private-window-pid"
    with subprocess.Popen([sys.executable, str(fixture), str(effect), str(ready)]) as process:
        try:
            diagnostics = {
                "fixture_ready": False,
                "foreground_pid_match": False,
                "observation": "not_attempted",
                "provider": "not_attempted",
            }
            fixture_pid = process.pid
            stable_sha, stable_since = None, 0.0
            capture_started = False
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                assert process.poll() is None, "AppKit fixture exited before observation"
                diagnostics["fixture_ready"] = ready.is_file()
                if not diagnostics["fixture_ready"]:
                    time.sleep(0.1)
                    continue
                fixture_pid = int(ready.read_text(encoding="ascii"))
                try:
                    with macos_ax.session() as api:
                        pid, _ = api.foreground()
                    diagnostics["foreground_pid_match"] = pid == fixture_pid
                    diagnostics["provider"] = "focused_window_read"
                except macos_ax.AXReadError as exc:
                    diagnostics["provider"] = (exc.stage, exc.code)
                    diagnostics["foreground_pid_match"] = False
                except (OSError, ValueError, AttributeError) as exc:
                    diagnostics["provider"] = type(exc).__name__
                    diagnostics["foreground_pid_match"] = False
                if diagnostics["foreground_pid_match"]:
                    if not capture_started:
                        start_private_capture(fixture_pid)
                        capture_started = True
                    result = service.invoke(
                        "computer_observe",
                        {"include_controls": True, "grounding_query": "Record test click"},
                        actor,
                    )
                    diagnostics["observation"] = result.get("code") or result.get(
                        "status", "missing"
                    )
                    native = result.get("native_controls") or {}
                    if native.get("process_id") == fixture_pid:
                        sha = result["sha256"]
                        if sha != stable_sha:
                            stable_sha, stable_since = sha, time.monotonic()
                        elif time.monotonic() - stable_since >= 1:
                            break
                    else:
                        stable_sha = None
                time.sleep(0.1)
            else:
                pytest.fail(f"private fixture observation failed: {diagnostics}")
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
                if (
                    receipt.get("steps_completed") != 1
                    or receipt.get("status") != "needs_verification"
                ):
                    safe_receipt = {
                        k: receipt.get(k)
                        for k in (
                            "status",
                            "code",
                            "error_code",
                            "steps_completed",
                            "executed",
                            "may_have_executed",
                        )
                    }
                    pytest.fail(
                        f"private AX effect mismatch: {safe_receipt}, effect_file={effect.exists()}"
                    )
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
