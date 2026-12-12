"""No Mac panel input may cross an unconfirmed window, folder, field or filename."""

from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from app.desktop_automation import macos_save_panel as panel


class Controls:
    def __init__(self, fault, destination):
        self.fault = fault
        self.destination = destination
        self.active = "panel"
        self.focus = "other" if fault == "wrong_focus" else "name"
        self.values = {"where": "original", "name": "old.txt"}
        self.events = []
        self.ax = SimpleNamespace(AXUIElementCreateApplication=lambda pid: "app")

    def own(self, obj):
        return obj

    def checked_pid(self, node):
        return 7

    def equal(self, left, right):
        return left == right

    def enabled(self, node):
        return True

    def attr(self, _, key):
        return self.active if key == "AXFocusedWindow" else self.focus

    def text(self, node, key):
        roles = {
            "panel": "AXWindow",
            "group": "AXSplitGroup",
            "name": "AXTextField",
            "where": "AXPopUpButton",
            "save": "AXButton",
            "cancel": "AXButton",
            "sheet": "AXSheet",
            "field": "AXTextField",
        }
        ids = {
            "panel": "ordinary" if self.fault == "ordinary" else "save-panel",
            "name": "saveAsNameTextField",
            "where": "where popup",
            "save": "OKButton",
            "cancel": "CancelButton",
            "sheet": "GoToWindow",
            "field": "PathTextField",
        }
        if key == "AXRole":
            return roles[node]
        if key == "AXIdentifier":
            return ids.get(node, "")
        return self.values.get(node, "")

    def children(self, node, limit):
        if node == "panel":
            return ["group", "sheet"] if self.active == "sheet" else ["group"]
        return {"group": ["name", "where", "save", "cancel"], "sheet": ["field"]}.get(node, [])

    def hotkey(self, *keys):
        self.events.append(keys)
        self.active, self.focus = "sheet", "field"

    def confirm_folder(self, key):
        assert self.active == "sheet" and key == "enter"
        self.events.append(key)
        self.active, self.focus = "panel", "name"
        if self.fault != "wrong_folder":
            self.values["where"] = self.destination.parent.name

    def press(self, node):
        assert node == "save" and self.active == "panel"
        self.events.append("save")

    def set_value(self, node, value):
        self.events.append(("set", node))
        self.values[node] = value
        if node == "field" and self.fault == "path_changed":
            self.values[node] = str(self.destination.parent.parent)
        if node == "name" and self.fault == "file_exists":
            self.destination.write_text("belongs to another writer")


@pytest.mark.parametrize(
    "fault",
    [
        "ok",
        "sheet_role_replaced",
        "panel_role_busy",
        "role_never_ready",
        "role_permission",
        "role_lost_after_input",
        "ordinary",
        "foreground_changed",
        "path_changed",
        "wrong_folder",
        "file_exists",
        "wrong_focus",
    ],
)
def test_native_save_confirms_each_transition_and_refuses_other_destinations(
    tmp_path, monkeypatch, fault
):
    folder = tmp_path / "computer-use" / "owner" / "save-as" / ("xcagi-" + "a" * 32)
    folder.mkdir(parents=True)
    path = folder / ("1" * 64 + ".txt")
    api = Controls(fault, path)
    original_text = api.text
    failures = []

    def read(node, key):
        if key == "AXRole" and api.events:
            if fault == "sheet_role_replaced" and node == "sheet" and not failures:
                failures.append(node)
                raise panel.macos_ax.AXReadError(key, -25202)
            if fault == "panel_role_busy" and "enter" in api.events and not failures:
                failures.append(node)
                raise panel.macos_ax.AXReadError(key, -25204)
            if fault in {"role_never_ready", "role_permission"} or (
                fault == "role_lost_after_input" and ("set", "field") in api.events
            ):
                failures.append(node)
                raise panel.macos_ax.AXReadError(key, -25211 if fault == "role_permission" else -25204)
        return original_text(node, key)

    monkeypatch.setattr(api, "text", read)

    def press_keys(api, app, keys):
        assert app == "app"
        if keys == panel._RETURN:
            api.confirm_folder("enter")
        else:
            assert keys == panel._GO_TO_FOLDER
            api.hotkey("command", "shift", "g")

    monkeypatch.setattr(panel, "_post_shortcut", press_keys)

    monkeypatch.setattr("app.utils.path_io.path_utils.get_app_data_dir", lambda: str(tmp_path))
    monkeypatch.setattr(panel.macos_ax, "session", lambda: nullcontext(api))
    monkeypatch.setattr(panel, "_window_number", lambda *_: 8)
    monkeypatch.setattr(
        panel, "_foreground_pid", lambda: 99 if fault == "foreground_changed" else 7
    )
    monkeypatch.setattr(panel, "_set_value", lambda api, node, value: api.set_value(node, value))
    clock = iter(range(1000))
    monkeypatch.setattr(
        panel, "time", SimpleNamespace(monotonic=lambda: next(clock) / 10, sleep=lambda _: None)
    )

    def execute():
        panel.save_to_slot(
            path, {"process_id": 7, "window_handle": 8}, lambda: False, lambda: None, lambda: None
        )

    if fault in {"role_permission", "role_lost_after_input"}:
        with pytest.raises(panel.macos_ax.AXReadError):
            execute()
        assert len(failures) == 1
        assert "enter" not in api.events and "save" not in api.events
    elif fault in {"ok", "sheet_role_replaced", "panel_role_busy"}:
        execute()
        assert len(failures) == (0 if fault == "ok" else 1)
        assert api.events == [
            ("command", "shift", "g"),
            ("set", "field"),
            "enter",
            ("set", "name"),
            "save",
        ]
    else:
        with pytest.raises(panel.SavePanelError):
            execute()
        assert "save" not in api.events
        if fault in {"ordinary", "foreground_changed", "wrong_focus"}:
            assert api.events == []
        if fault == "role_never_ready":
            assert 1 < len(failures) <= 30
            assert api.events == [("command", "shift", "g")]
        if fault == "path_changed":
            assert "enter" not in api.events


def test_targeted_shortcut_releases_pressed_modifiers_after_a_failed_key(monkeypatch):
    events = []

    def post(app, char, code, down):
        assert app == "original-application"
        events.append((code, down))
        return -1 if code == 5 and down else 0

    api = SimpleNamespace(ax=SimpleNamespace(AXUIElementPostKeyboardEvent=post))
    monkeypatch.setattr(panel.time, "sleep", lambda _: None)
    with pytest.raises(panel.SavePanelError, match="native_key_unconfirmed"):
        panel._post_shortcut(api, "original-application", panel._GO_TO_FOLDER)
    assert events == [(55, True), (56, True), (5, True), (5, False), (56, False), (55, False)]
