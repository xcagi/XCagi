"""Keyboard effects stay on the approved native window, including after clipboard IO."""

from unittest.mock import Mock

import pytest

from app.application.computer_use import ComputerUseService
from app.desktop_automation import computer_desktop as native
from tests.test_computer_use_desktop import desktop as desktop
from tests.test_computer_use_desktop import run


@pytest.mark.parametrize("system", ["Windows", "Darwin"])
@pytest.mark.parametrize("current", [(41, 6), (40, 7), None, OSError("unavailable")])
def test_unknown_or_changed_window_prevents_any_input(desktop, monkeypatch, system, current):
    monkeypatch.setattr(native.platform, "system", lambda: system)
    monkeypatch.setattr(native, "_capture_allowed", lambda: None)
    monkeypatch.setattr(native.MacDriver, "accessibility_trusted", lambda _: True)
    provider = native.macos_controls if system == "Darwin" else native.windows_controls
    reader = Mock(side_effect=[current])
    monkeypatch.setattr(provider, "foreground_identity", reader)
    desktop[-1].update(window_handle=40, process_id=6)
    outcome = run(desktop, [{"action": "type", "text": "private"}])
    assert outcome["code"] == "foreground_changed" and outcome["status"] == "stale_observation"
    assert outcome["steps_completed"] == 0 and outcome["may_have_executed"] is False
    assert not desktop[1].calls
    reader.assert_called_once_with()


def test_same_window_can_type_then_enter_but_switch_refuses_second_input(desktop, monkeypatch):
    desktop[-1].update(window_handle=40, process_id=6)
    reader = Mock(side_effect=[(40, 6), (41, 6)])
    monkeypatch.setattr(native.windows_controls, "foreground_identity", reader)
    steps = [{"action": "type", "text": "report"}, {"action": "press", "keys": ["enter"]}]
    outcome = run(desktop, steps)
    assert outcome["code"] == "foreground_changed" and outcome["status"] == "outcome_unknown"
    assert outcome["steps_completed"] == 1 and outcome["may_have_executed"] is True
    assert [call[0] for call in desktop[1].calls] == ["write"]


def test_clipboard_focus_loss_restores_text_without_pasting(desktop, monkeypatch):
    _, gui, clipboard, snapshot = desktop
    snapshot.update(window_handle=40, process_id=6)
    monkeypatch.setattr(
        native.windows_controls,
        "foreground_identity",
        lambda: (40, 6) if not clipboard.copied else (41, 6),
    )
    outcome = run(desktop, [{"action": "type", "text": "测试"}])
    assert outcome["code"] == "foreground_changed" and outcome["steps_completed"] == 0
    assert outcome["status"] == "outcome_unknown" and outcome["may_have_executed"]
    assert gui.calls == [] and clipboard.copied == ["测试", "private original clipboard"]


@pytest.mark.parametrize("bound", [True, False])
def test_type_then_enter_accepts_its_own_screen_change(desktop, monkeypatch, bound):
    reader = Mock(return_value=(40, 6))
    monkeypatch.setattr(native.windows_controls, "foreground_identity", reader)
    if bound:
        desktop[-1].update(window_handle=40, process_id=6)
    outcome = run(
        desktop, [{"action": "type", "text": "report"}, {"action": "press", "keys": ["enter"]}]
    )
    assert outcome["steps_completed"] == 2
    assert reader.call_count == (2 if bound else 0)
    assert [entry[0] for entry in desktop[1].calls] == ["write", "press", "key_up"]


def test_truncated_observation_retains_focus_without_authorizing_buttons(desktop, tmp_path):
    observed = {
        **desktop[-1],
        "native_controls": {
            "truncated": True,
            "window_handle": 40,
            "process_id": 6,
            "controls": [],
        },
    }
    service = ComputerUseService(tmp_path)
    result = service._save_observation("host", observed, None)
    saved = service._read(service._path("host", "observation", result["snapshot_id"]))
    assert (saved["window_handle"], saved["process_id"]) == (40, 6)
    assert not saved.get("button_ids")
