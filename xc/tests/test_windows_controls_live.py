"""Opt-in UI Automation smoke test for an interactive Windows session."""

import os
import subprocess
import sys
import time

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or os.environ.get("XCAGI_TEST_WINDOWS_UIA_LIVE") != "1",
    reason="set XCAGI_TEST_WINDOWS_UIA_LIVE=1 on an interactive Windows desktop",
)

_WINDOW = """
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName PresentationFramework
$window = New-Object System.Windows.Window
$window.Title = 'XCagi UI Automation smoke test'
$window.Width = 360
$window.Height = 200
$window.Left = 40
$window.Top = 40
$window.WindowStartupLocation = 'Manual'
$window.Topmost = $true
$button = New-Object System.Windows.Controls.Button
$button.Content = 'Record test click'
[System.Windows.Automation.AutomationProperties]::SetAutomationId($button, 'RecordTestClick')
$window.Content = $button
$window.Add_ContentRendered({
    [void]$window.Activate()
    $handle = [System.Windows.Interop.WindowInteropHelper]::new($window).Handle.ToInt64()
    [IO.File]::WriteAllText($env:XCAGI_UIA_READY + '.tmp', [string]$handle)
    [IO.File]::Move($env:XCAGI_UIA_READY + '.tmp', $env:XCAGI_UIA_READY)
})
$button.Add_Click({
    [IO.File]::AppendAllText($env:XCAGI_UIA_EFFECT, 'clicked')
    $window.Close()
})
[void]$window.ShowDialog()
"""


def test_native_button_invokes_only_the_observed_fixture_window(tmp_path):
    import win32gui
    import win32process

    from app.desktop_automation.windows_controls import (
        inspect_window_controls,
        invoke_observed_button,
    )

    ready, effect = tmp_path / "window.txt", tmp_path / "effect.txt"
    with subprocess.Popen(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-STA", "-Command", _WINDOW],
        env={**os.environ, "XCAGI_UIA_READY": str(ready), "XCAGI_UIA_EFFECT": str(effect)},
        creationflags=subprocess.CREATE_NO_WINDOW,
    ) as process:
        try:
            deadline = time.monotonic() + 15
            while not ready.exists():
                assert process.poll() is None, "WPF fixture exited before showing its window"
                assert time.monotonic() < deadline, "WPF fixture failed to show its window"
                time.sleep(0.05)
            handle = int(ready.read_text(encoding="utf-8-sig"))

            def fixture_has_focus():
                return (
                    win32gui.GetForegroundWindow() == handle
                    and win32process.GetWindowThreadProcessId(handle)[1] == process.pid
                )

            deadline = time.monotonic() + 3
            while not fixture_has_focus():
                assert time.monotonic() < deadline, (
                    "the fixture requires foreground focus on the primary display"
                )
                time.sleep(0.05)
            observed = inspect_window_controls()
            assert observed and (observed["window_handle"], observed["process_id"]) == (
                handle,
                process.pid,
            )
            buttons = [
                control
                for control in observed["controls"]
                if control["automation_id"] == "RecordTestClick"
            ]
            assert len(buttons) == 1 and buttons[0]["control_type"] == "Button"
            assert not invoke_observed_button(
                handle, process.pid, "RecordTestClick", before_invoke=lambda: False
            )
            assert not effect.exists()
            assert invoke_observed_button(
                handle, process.pid, "RecordTestClick", before_invoke=fixture_has_focus
            )
            assert process.wait(timeout=10) == 0
            assert effect.read_text(encoding="utf-8-sig") == "clicked"
        finally:
            if process.poll() is None:
                process.kill()
