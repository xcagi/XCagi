"""Save one host-issued file using the observed native NSSavePanel and its folder sheet."""

from __future__ import annotations

import ctypes as C
import os
import re
import time
from collections.abc import Callable
from pathlib import Path

from app.desktop_automation import macos_ax
from app.desktop_automation.macos_controls import _window_number


class SavePanelError(ValueError):
    """A stable stage name, without window labels, application paths or field values."""


def _require(condition, stage):
    if not condition:
        raise SavePanelError(stage)


def _unique(api, parent, role, identifier):
    matches = [
        node
        for node in api.children(parent, 64)
        if api.text(node, "AXRole") == role
        and (identifier is None or api.text(node, "AXIdentifier") == identifier)
    ]
    _require(len(matches) == 1, "native_control_missing")
    return matches[0]


def _set_value(api, node, value):
    pointer = C.c_void_p
    setter = api.ax.AXUIElementSetAttributeValue
    setter.argtypes, setter.restype = [pointer, pointer, pointer], C.c_int32
    writable = api.ax.AXUIElementIsAttributeSettable
    writable.argtypes, writable.restype = [pointer, pointer, C.POINTER(C.c_bool)], C.c_int32
    key = api.key("AXValue")
    flag = C.c_bool(False)
    _require(writable(node, key, C.byref(flag)) == 0 and flag.value, "native_field_readonly")
    text = api.own(api.cf.CFStringCreateWithCString(None, value.encode("utf-8"), 0x08000100))
    _require(setter(node, key, text) == 0, "native_field_write_unconfirmed")
    _require(api.text(node, "AXValue") == value, "native_field_value_mismatch")


def _post_shortcut(api, app, keys):
    """Post only to the panel's owning application, releasing every pressed key."""
    post = api.ax.AXUIElementPostKeyboardEvent
    post.argtypes, post.restype = [C.c_void_p, C.c_uint16, C.c_uint16, C.c_bool], C.c_int32
    pressed = []
    release_error = False
    try:
        for char, code in keys:
            pressed.append((char, code))
            _require(post(app, char, code, True) == 0, "native_key_unconfirmed")
            time.sleep(0.03)
    finally:
        for char, code in reversed(pressed):
            release_error |= post(app, char, code, False) != 0
            time.sleep(0.03)
        _require(not release_error, "native_key_release_unconfirmed")


# AppKit virtual key codes for Command, Shift, G, and Return on the native folder sheet.
_GO_TO_FOLDER = ((0, 55), (0, 56), (ord("G"), 5))
_RETURN = ((13, 36),)


def _foreground_pid():
    for row in macos_ax.onscreen_windows():
        if row.get("kCGWindowLayer") == 0 and row.get("kCGWindowOwnerPID"):
            return int(row["kCGWindowOwnerPID"])
    return None


def save_to_slot(
    path: Path, expected: dict, cancelled: Callable, before_action: Callable, mark_started: Callable
) -> None:
    """Only the fixed folder shortcut, its Return key and named AX controls can act."""
    from app.application.shipment_excel_elt_security import _open_directory_under_root
    from app.utils.path_io.path_utils import get_app_data_dir

    pid, number = expected.get("process_id"), expected.get("window_handle")
    _require(
        type(pid) is int and type(number) is int and pid > 0 and number > 0,
        "native_observation_required",
    )
    _require(
        path.is_absolute()
        and path.parent.parent.name == "save-as"
        and re.fullmatch(r"xcagi-[a-f0-9]{32}", path.parent.name)
        and re.fullmatch(r"[a-f0-9]{64}\.(txt|csv)", path.name),
        "invalid_native_slot",
    )
    base = Path(get_app_data_dir()).resolve()
    pinned = _open_directory_under_root(base, path.parent, create=False)
    try:

        def fresh_slot():
            current = _open_directory_under_root(base, path.parent, create=False)
            try:
                _require(
                    os.path.samestat(os.fstat(current), os.fstat(pinned)), "native_folder_changed"
                )
                try:
                    os.stat(path.name, dir_fd=current, follow_symlinks=False)
                except FileNotFoundError:
                    return
                raise SavePanelError("native_slot_occupied")
            finally:
                os.close(current)

        fresh_slot()
        with macos_ax.session() as api:
            app = api.own(api.ax.AXUIElementCreateApplication(pid))
            panel = api.attr(app, "AXFocusedWindow")
            _require(
                panel
                and api.checked_pid(panel) == pid
                and api.text(panel, "AXRole") == "AXWindow"
                and api.text(panel, "AXIdentifier") == "save-panel"
                and _window_number(api, pid, panel) == number,
                "native_panel_identity",
            )

            def guard():
                _require(not cancelled(), "native_save_cancelled")
                _require(
                    _foreground_pid() == pid and _window_number(api, pid, panel) == number,
                    "native_foreground_changed",
                )
                return api.attr(app, "AXFocusedWindow")

            def controls():
                _require(api.equal(guard(), panel), "native_panel_not_focused")
                group = _unique(api, panel, "AXSplitGroup", None)
                name = _unique(api, group, "AXTextField", "saveAsNameTextField")
                where = _unique(api, group, "AXPopUpButton", "where popup")
                save = _unique(api, group, "AXButton", "OKButton")
                _unique(api, group, "AXButton", "CancelButton")
                _require(
                    all(api.checked_pid(node) == pid for node in (name, where, save)),
                    "native_control_owner_changed",
                )
                return name, where, save

            def folder_field():
                sheet = guard()
                if api.equal(sheet, panel):
                    return None
                _require(
                    sheet
                    and api.checked_pid(sheet) == pid
                    and api.text(sheet, "AXRole") == "AXSheet"
                    and api.text(sheet, "AXIdentifier") == "GoToWindow"
                    and api.equal(_unique(api, panel, "AXSheet", "GoToWindow"), sheet),
                    "native_folder_sheet_changed",
                )
                field = _unique(api, sheet, "AXTextField", "PathTextField")
                _require(
                    api.checked_pid(field) == pid
                    and api.equal(field, api.attr(app, "AXFocusedUIElement")),
                    "native_path_focus_changed",
                )
                return field

            def wait_for(probe, stage):
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    try:
                        value = probe()
                    except macos_ax.AXReadError as exc:
                        # AppKit may replace the sheet's AX nodes during a transition.
                        # Retry only the read-only probe, including guard(), within
                        # the same deadline. Never repeat input or the Save press.
                        if exc.stage != "AXRole" or exc.code not in {-25202, -25204}:
                            raise
                        value = None
                    if value:
                        return value
                    time.sleep(0.05)
                raise SavePanelError(stage)

            controls()
            before_action()
            name, _, _ = controls()
            _require(
                api.equal(api.attr(app, "AXFocusedUIElement"), name),
                "native_filename_focus_changed",
            )
            mark_started()
            _post_shortcut(api, app, _GO_TO_FOLDER)
            field = wait_for(folder_field, "native_folder_sheet_unavailable")
            before_action()
            _require(api.equal(folder_field(), field), "native_path_identity_changed")
            _set_value(api, field, str(path.parent))
            before_action()
            _require(
                api.equal(folder_field(), field) and api.text(field, "AXValue") == str(path.parent),
                "native_path_unconfirmed",
            )
            _post_shortcut(api, app, _RETURN)

            def selected_controls():
                if not api.equal(guard(), panel):
                    folder_field()
                    return None
                name, where, save = controls()
                return (
                    (name, where, save) if api.text(where, "AXValue") == path.parent.name else None
                )

            name, _, _ = wait_for(selected_controls, "native_destination_unconfirmed")
            before_action()
            selected = selected_controls()
            _require(selected and api.equal(selected[0], name), "native_filename_identity_changed")
            _set_value(api, name, path.name)
            before_action()
            fresh_slot()
            selected = selected_controls()
            _require(
                selected
                and api.equal(selected[0], name)
                and api.text(name, "AXValue") == path.name
                and api.enabled(selected[2]) is True,
                "native_filename_unconfirmed",
            )
            api.press(selected[2])
    finally:
        os.close(pinned)
