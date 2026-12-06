from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.desktop_automation import windows_controls as native


class Element:
    def __init__(self, role, identity="", *, name="", children=(), pid=40, protected=False):
        self.control_type = role
        self.automation_id = identity
        self.name = name
        self.element = SimpleNamespace(CurrentIsPassword=protected)
        self.process_id = pid
        self.enabled = True
        self.visible = True
        self.rectangle = SimpleNamespace(left=1, top=2, right=5, bottom=6)
        self.iter_children = Mock(side_effect=lambda: iter(children))


@pytest.fixture
def foreground(monkeypatch):
    monkeypatch.setattr(native, "sys", SimpleNamespace(platform="win32"))
    button = Element("Button", "submit", name="Submit")
    pattern = Mock()
    window = native._Window(
        handle=42,
        process_id=40,
        root=Element("Window", children=[button]),
        size=(100, 100),
        foreground=Mock(return_value=(42, 40)),
        invoke_pattern=Mock(return_value=pattern),
    )
    monkeypatch.setattr(native, "_window", lambda: nullcontext(window))
    return window, button, pattern


def invoke(*, before=lambda: True):
    return native.invoke_observed_button(42, 40, "submit", before_invoke=before)


def test_read_only_metadata_skips_protected_foreign_and_off_display_controls(foreground):
    window, button, pattern = foreground
    edit = Element("Edit", "orderNumber", name="sensitive value")
    password = Element("Edit", "password", protected=True)
    hidden = Element("Button", "hidden")
    hidden.visible = False
    other_display = Element("Button", "otherDisplay")
    other_display.rectangle.right = 101
    foreign = Element("Window", pid=900)
    window.root.iter_children.side_effect = lambda: iter(
        [
            edit,
            button,
            password,
            foreign,
            hidden,
            other_display,
        ]
    )

    observed = native.inspect_window_controls()

    assert observed == {
        "window_handle": 42,
        "process_id": 40,
        "input_size": [100, 100],
        "truncated": False,
        "controls": [
            {
                "automation_id": "orderNumber",
                "control_type": "Edit",
                "name": "",
                "enabled": True,
                "bounds": [1, 2, 5, 6],
            },
            {
                "automation_id": "submit",
                "control_type": "Button",
                "name": "Submit",
                "enabled": True,
                "bounds": [1, 2, 5, 6],
            },
        ],
    }
    for pruned in (edit, password, foreign):
        pruned.iter_children.assert_not_called()
    window.invoke_pattern.assert_not_called()
    pattern.Invoke.assert_not_called()


def test_success_calls_only_native_invoke_once(foreground):
    window, button, pattern = foreground
    before = Mock(return_value=True)
    assert invoke(before=before)
    before.assert_called_once_with()
    window.invoke_pattern.assert_called_once_with(button.element, "Invoke")
    pattern.Invoke.assert_called_once_with()


@pytest.mark.parametrize(
    "failure",
    [
        "disabled",
        "offscreen",
        "foreign",
        "protected",
        "role",
        "wrong_id",
        "missing",
        "replaced_window",
        "changed_focus",
        "changed_pid",
        "no_pattern",
        "veto",
    ],
)
def test_pre_input_failures_never_invoke(foreground, failure):
    window, button, pattern = foreground
    if failure == "disabled":
        button.enabled = False
    elif failure == "offscreen":
        button.rectangle.left = -1
    elif failure == "foreign":
        button.process_id = 900
    elif failure == "protected":
        button.element.CurrentIsPassword = True
    elif failure == "role":
        button.control_type = "Edit"
    elif failure == "wrong_id":
        button.automation_id = "Submit"
    elif failure == "missing":
        window.root.iter_children.side_effect = lambda: iter(())
    elif failure == "replaced_window":
        window.handle = 50
    elif failure == "changed_focus":
        window.foreground.return_value = (49, 40)
    elif failure == "changed_pid":
        window.foreground.return_value = (42, 41)
    elif failure == "no_pattern":
        window.invoke_pattern.side_effect = ValueError("Invoke unavailable")

    assert not invoke(before=lambda: failure != "veto")
    pattern.Invoke.assert_not_called()


def test_duplicate_including_hidden_button_is_ambiguous(foreground):
    window, button, pattern = foreground
    duplicate = Element("Button", "submit")
    duplicate.visible = False
    window.root.iter_children.side_effect = lambda: iter([button, duplicate])
    observed = native.inspect_window_controls()
    assert observed["controls"][0]["automation_id"] == ""
    assert not invoke()
    pattern.Invoke.assert_not_called()


@pytest.mark.parametrize("kind", ["disabled", "offscreen", "renamed", "protected", "foreign"])
def test_native_readiness_rechecked_after_approval_callback(foreground, kind):
    _, button, pattern = foreground

    def change_after_check():
        if kind == "disabled":
            button.enabled = False
        elif kind == "offscreen":
            button.rectangle.left = -1
        elif kind == "renamed":
            button.automation_id = "different"
        elif kind == "protected":
            button.element.CurrentIsPassword = True
        else:
            button.process_id = 41
        return True

    assert not invoke(before=change_after_check)
    pattern.Invoke.assert_not_called()


@pytest.mark.parametrize("kind", ["disabled", "offscreen", "visible"])
def test_all_duplicate_buttons_lose_action_identifier(foreground, kind):
    window, button, pattern = foreground
    duplicate = Element("Button", "submit")
    if kind == "disabled":
        duplicate.enabled = False
    elif kind == "offscreen":
        duplicate.rectangle.right = 101
    window.root.iter_children.side_effect = lambda: iter([button, duplicate])
    observed = native.inspect_window_controls()
    assert not observed["truncated"]
    assert observed["controls"]
    assert all(c["automation_id"] == "" for c in observed["controls"])
    assert not invoke()
    pattern.Invoke.assert_not_called()


def test_incomplete_scan_never_proves_a_unique_button(foreground, monkeypatch):
    window, button, pattern = foreground
    window.root.iter_children.side_effect = lambda: iter([button, Element("Pane")])
    monkeypatch.setattr(native, "_MAX_ELEMENTS", 2)
    observed = native.inspect_window_controls()
    assert observed["truncated"] and len(observed["controls"]) == 1
    assert observed["controls"][0]["automation_id"] == ""
    assert not invoke()
    pattern.Invoke.assert_not_called()


def test_native_provider_failure_after_invoke_is_indeterminate(foreground):
    _, _, pattern = foreground
    pattern.Invoke.side_effect = OSError("provider disconnected")
    with pytest.raises(RuntimeError, match="outcome is unknown"):
        invoke()
    pattern.Invoke.assert_called_once_with()


@pytest.mark.parametrize("value", ["pad\x00", "a" * 257, ""])
def test_unusable_ids_are_never_truncated_into_an_action_target(foreground, value):
    _, button, pattern = foreground
    button.automation_id = value
    assert native.inspect_window_controls()["controls"][0]["automation_id"] == ""
    assert not native.invoke_observed_button(42, 40, value, before_invoke=lambda: True)
    pattern.Invoke.assert_not_called()


def test_focus_changed_during_observation_discards_metadata(foreground):
    window, _, _ = foreground
    window.foreground.return_value = (49, 40)
    assert native.inspect_window_controls() is None


def test_optional_backend_is_not_loaded_on_other_platforms(foreground, monkeypatch):
    monkeypatch.setattr(native, "sys", SimpleNamespace(platform="linux"))
    backend = Mock(side_effect=AssertionError("Windows modules were imported"))
    monkeypatch.setattr(native, "_window", backend)
    assert native.inspect_window_controls() is None
    assert not invoke()
    backend.assert_not_called()


def test_click_text_rejects_renamed_native_button_at_invoke(foreground):
    _, button, pattern = foreground

    def rename():
        button.name = "Delete"
        return True

    assert not native.invoke_observed_button(
        42, 40, "submit", expected_name="Submit", before_invoke=rename
    )
    pattern.Invoke.assert_not_called()
