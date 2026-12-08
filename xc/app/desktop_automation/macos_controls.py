"""Bounded accessibility inspection and AXPress on the focused macOS window."""

import math
import sys
import time
from collections import Counter

from app.desktop_automation import macos_ax
from app.desktop_automation.control_grounding import normalized_text
from app.utils.operational_errors import BOUNDARY_ERRORS

_MAX_ELEMENTS = 160
_EDIT_ROLES = {"AXTextField", "AXTextArea", "AXComboBox", "AXSecureTextField"}
_NAMED_ROLES = {"AXButton", "AXCheckBox", "AXRadioButton", "AXMenuItem", "AXLink"}


def _onscreen_windows():
    from Quartz import (
        CGWindowListCopyWindowInfo,
        kCGNullWindowID,
        kCGWindowListExcludeDesktopElements,
        kCGWindowListOptionOnScreenOnly,
    )

    return (
        CGWindowListCopyWindowInfo(
            kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements, kCGNullWindowID
        )
        or ()
    )


def _window_number(api, pid, window):
    """Resolve a unique live CGWindowID, stable across worker processes."""
    pos = api.pair(window, "AXPosition", 1)
    size = api.pair(window, "AXSize", 2)
    if not pos or not size or not all(math.isfinite(v) for v in (*pos, *size)) or min(size) <= 0:
        return None
    matches = []
    for row in _onscreen_windows():
        if row.get("kCGWindowOwnerPID") != pid or row.get("kCGWindowLayer") != 0:
            continue
        rect = row.get("kCGWindowBounds") or {}
        frame = [rect.get(k) for k in ("X", "Y", "Width", "Height")]
        # Quartz may round the AX frame to the nearest screen point.
        if all(
            actual is not None and abs(actual - expected) <= 0.5
            for actual, expected in zip(frame, (*pos, *size))
        ):
            matches.append(row.get("kCGWindowNumber"))
    if len(matches) == 1 and matches[0] is not None and matches[0] > 0:
        return int(matches[0])
    return None


def _size():
    from Quartz import CGDisplayBounds, CGMainDisplayID

    bounds = CGDisplayBounds(CGMainDisplayID())
    return int(bounds.size.width), int(bounds.size.height)


def _bounds(api, node, size):
    pos = api.pair(node, "AXPosition", 1)
    extent = api.pair(node, "AXSize", 2)
    if not pos or not extent or not all(math.isfinite(v) for v in (*pos, *extent)):
        return None
    x, y = pos
    w, h = extent
    if w <= 0 or h <= 0 or not (0 <= x < x + w <= size[0] and 0 <= y < y + h <= size[1]):
        return None
    return [math.floor(x), math.floor(y), math.ceil(x + w), math.ceil(y + h)]


def _identity(api, node):
    value = api.text(node, "AXIdentifier")
    return value if 0 < len(value) <= 256 and all(c.isprintable() for c in value) else ""


def _scan(api, pid, window, size):
    stack = [window]
    controls, matches = [], {}
    counts = Counter()
    deadline = time.monotonic() + 2
    seen = 0
    try:
        while stack:
            if time.monotonic() >= deadline:
                raise ValueError("scan timed out")
            node = stack.pop()
            seen += 1
            if seen > _MAX_ELEMENTS or api.checked_pid(node) != pid:
                raise ValueError("AX scope changed")
            role = api.text(node, "AXRole")
            if not role:
                raise ValueError("unknown AX role")
            private = role in _EDIT_ROLES or api.text(node, "AXSubrole") == "AXSecureTextField"
            if node != window:
                identity = _identity(api, node) if role == "AXButton" and not private else ""
                if identity:
                    counts[identity] += 1  # include hidden and disabled duplicates
                    matches[identity] = node
                bounds = _bounds(api, node, size)
                if bounds:
                    controls.append(
                        {
                            "automation_id": identity,
                            "control_type": "Edit" if private else role.removeprefix("AX"),
                            "name": api.text(node, "AXTitle")[:128]
                            if not private and role in _NAMED_ROLES
                            else "",
                            "bounds": bounds,
                            "enabled": None if private else api.enabled(node),
                        }
                    )
            if not private:
                stack.extend(api.children(node, _MAX_ELEMENTS - seen - len(stack)))
        if time.monotonic() >= deadline:
            raise ValueError("scan timed out")
        complete = True
    except ValueError:
        complete = False
    for control in controls:
        if not complete or counts[control["automation_id"]] != 1:
            control["automation_id"] = ""
    unique = {key: value for key, value in matches.items() if complete and counts[key] == 1}
    return controls, unique, complete


def _focused(api, pid, window):
    current_pid, current = api.foreground()
    return pid == current_pid and api.equal(window, current)


def foreground_identity() -> tuple[int, int] | None:
    """Resolve only the current focused AX window to its stable Quartz window number."""
    with macos_ax.session() as api:
        pid, window = api.foreground()
        number = _window_number(api, pid, window)
        if number is not None and _focused(api, pid, window):
            return number, pid
    return None


def inspect_window_controls():
    if sys.platform != "darwin":
        return None
    try:
        with macos_ax.session() as api:
            pid, window = api.foreground()
            size = _size()
            controls, _, complete = _scan(api, pid, window, size)
            number = _window_number(api, pid, window)
            if number is None:
                complete = False
                for control in controls:
                    control["automation_id"] = ""
            if _focused(api, pid, window):
                return {
                    "source": "ax",
                    "process_id": pid,
                    "window_handle": number,
                    "input_size": list(size),
                    "controls": controls,
                    "truncated": not complete,
                }
    except BOUNDARY_ERRORS:
        pass
    return None


def invoke_observed_button(
    window_handle, process_id, automation_id, *, before_invoke, expected_name=None
):
    if sys.platform != "darwin" or not isinstance(automation_id, str) or not automation_id:
        return False
    attempted = False
    try:
        with macos_ax.session() as api:
            pid, window = api.foreground()
            if (
                pid != process_id
                or type(window_handle) is not int
                or _window_number(api, pid, window) != window_handle
            ):
                return False
            size = _size()
            _, targets, _ = _scan(api, pid, window, size)
            target = targets.get(automation_id)
            if not target or not before_invoke():
                return False
            # Read the tree again after the screen and cancellation checks.
            _, targets, _ = _scan(api, pid, window, size)
            if not api.equal(target, targets.get(automation_id)):
                return False
            bounds = _bounds(api, target, size)
            if (
                not bounds
                or not before_invoke()
                or api.enabled(target) is not True
                or api.text(target, "AXRole") != "AXButton"
                or _identity(api, target) != automation_id
                or not api.equal(api.attr(target, "AXWindow"), window)
                or (
                    expected_name is not None
                    and normalized_text(api.text(target, "AXTitle"))
                    != normalized_text(expected_name)
                )
                or not api.hit(target, bounds)
                or _window_number(api, pid, window) != window_handle
                or not _focused(api, pid, window)
            ):
                return False
            attempted = True
            api.press(target)
            return True
    except BOUNDARY_ERRORS as exc:
        if attempted:
            raise RuntimeError("native invocation outcome is unknown") from exc
        return False
