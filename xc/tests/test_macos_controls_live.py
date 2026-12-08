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
from tests.fixtures.macos_native_shot_probe import start_private_capture as start_private_capture

pytestmark = pytest.mark.skipif(
    sys.platform != "darwin" or os.environ.get("XCAGI_TEST_MACOS_AX_LIVE") != "1",
    reason="requires an isolated logged-in Mac with Accessibility and Screen Recording granted",
)


def _fixture_focus_diagnostics(fixture_pid):
    """Read native metadata only; never print titles, control text or screen contents."""
    from app.desktop_automation import macos_ax

    report = {
        "onscreen_fixture_window": any(
            row.get("kCGWindowOwnerPID") == fixture_pid and row.get("kCGWindowLayer") == 0
            for row in macos_ax.onscreen_windows()
        )
    }

    def probe(stage, read):
        try:
            value = read()
            report[stage] = bool(value)
            return value
        except macos_ax.AXReadError as exc:
            report[stage] = (exc.stage, exc.code)
        except (OSError, ValueError, AttributeError) as exc:
            report[stage] = type(exc).__name__
        return None

    try:
        with macos_ax.session() as api:
            system = api.own(api.ax.AXUIElementCreateSystemWide())
            for key in ("AXFocusedApplication", "AXFocusedUIElement"):
                element = probe(key, lambda: api.attr(system, key))
                if element:
                    probe(key + "_fixture_owner", lambda: api.checked_pid(element) == fixture_pid)
            app = api.own(api.ax.AXUIElementCreateApplication(fixture_pid))
            for key in ("AXFocusedWindow", "AXMainWindow"):
                window = probe(key, lambda: api.attr(app, key))
                if window:
                    probe(key + "_fixture_owner", lambda: api.checked_pid(window) == fixture_pid)
                    probe(key + "_window_role", lambda: api.text(window, "AXRole") == "AXWindow")
    except macos_ax.AXReadError as exc:
        report["session"] = (exc.stage, exc.code)
    return report


def test_macos_approved_ax_button_writes_exactly_one_effect(
    agent_setup, tmp_path, monkeypatch, start_private_capture
):
    from Quartz import CGPreflightScreenCaptureAccess

    from app.application.computer_use import ComputerUseService
    from app.desktop_automation import macos_ax, macos_controls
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
                diagnostics.update(_fixture_focus_diagnostics(fixture_pid))
                pytest.fail(f"private fixture observation failed: {diagnostics}")
            assert (
                result["grounding"]["source"] == "ax"
                and result["grounding"]["status"] == "candidate"
            )
            assert result["grounding"]["candidates"][0]["automation_id"] == "RecordTestClick"
            # Read-only diagnostics for the actual worker's two observation
            # paths. Only emit geometric deltas for this opaque private fixture.
            import base64
            import io
            import threading
            from collections import deque

            from PIL import Image, ImageChops

            from app.desktop_automation.computer_desktop import PyAutoGuiComputer

            approved_image = Image.open(
                io.BytesIO(base64.b64decode(result["data_url"].split(",", 1)[1]))
            ).convert("RGB")
            captures, observations = deque(maxlen=16), deque(maxlen=8)
            capture = PyAutoGuiComputer._capture
            observe = PyAutoGuiComputer.observe
            parent_pid = os.getpid()

            def trace_capture(self, gui):
                state, image = capture(self, gui)
                matching_size = approved_image.size == image.size
                delta = (
                    ImageChops.difference(approved_image, image).getbbox()
                    if matching_size
                    else "size_changed"
                )
                captures.append(
                    {
                        "main": threading.current_thread() is threading.main_thread(),
                        "same_process": os.getpid() == parent_pid,
                        "bbox": delta,
                        "png_equal": state.get("sha256") == result["sha256"],
                    }
                )
                return state, image

            def trace_observe(self, **kwargs):
                actual = observe(self, **kwargs)
                native = actual.get("native_controls") or {}
                grounding = actual.get("grounding") or {}
                observations.append(
                    {
                        "main": threading.current_thread() is threading.main_thread(),
                        "same_process": os.getpid() == parent_pid,
                        "code": actual.get("code"),
                        "status": actual.get("status"),
                        "owner_matches": native.get("process_id") == fixture_pid,
                        "window_matches": native.get("window_handle")
                        == result["native_controls"]["window_handle"],
                        "source": grounding.get("source"),
                        "grounding_status": grounding.get("status"),
                        "truncated": native.get("truncated"),
                        "match_count": grounding.get("match_count"),
                    }
                )
                return actual

            monkeypatch.setattr(PyAutoGuiComputer, "_capture", trace_capture)
            monkeypatch.setattr(PyAutoGuiComputer, "observe", trace_observe)
            native_guards = []
            invoke = macos_controls.invoke_observed_button

            def traced_invoke(*args, before_invoke, **kwargs):
                def recorded_guard():
                    try:
                        allowed = before_invoke()
                    except Exception as exc:
                        native_guards.append(type(exc).__name__)
                        raise
                    native_guards.append(allowed)
                    return allowed

                native_guards.append("native_dispatch")
                return invoke(*args, before_invoke=recorded_guard, **kwargs)

            monkeypatch.setattr(macos_controls, "invoke_observed_button", traced_invoke)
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
                    geometry = {}
                    current = PyAutoGuiComputer().observe()
                    geometry["screen_matches_approved"] = (
                        current.get("sha256") == result["sha256"]
                        if current.get("success")
                        else current.get("code")
                    )
                    try:
                        with macos_ax.session() as api:
                            owner, focused = api.foreground()
                            if owner == fixture_pid:
                                size = macos_controls._size()
                                _, targets, complete = macos_controls._scan(
                                    api, owner, focused, size
                                )
                                target = targets.get("RecordTestClick")
                                geometry["complete_private_tree"] = complete
                                geometry["same_button"] = bool(target)
                                if target:
                                    bounds = macos_controls._bounds(api, target, size)
                                    geometry.update(
                                        enabled=api.enabled(target),
                                        inside_primary=bool(bounds),
                                        window_match=api.equal(
                                            api.attr(target, "AXWindow"), focused
                                        ),
                                        label_match=api.text(target, "AXTitle")
                                        == "Record test click",
                                        hit_match=bool(bounds and api.hit(target, bounds)),
                                    )
                    except macos_ax.AXReadError as exc:
                        geometry["read_error"] = (exc.stage, exc.code)
                    except (OSError, ValueError, AttributeError) as exc:
                        geometry["read_error"] = type(exc).__name__
                    pytest.fail(
                        f"private AX effect mismatch: {safe_receipt}, guards={native_guards}, "
                        f"live={geometry}, effect_file={effect.exists()}, observations={list(observations)}, captures={list(captures)}"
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
