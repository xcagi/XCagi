"""Allowed browser actions and parameter boundaries, independent of adapters."""

from __future__ import annotations

from typing import Any

from app.domain.browser_policy import canonical_origin

BROWSER_ACTIONS = frozenset(
    {
        "browser_navigate",
        "browser_snapshot",
        "browser_click",
        "browser_type",
        "browser_fill_form",
        "browser_select_option",
        "browser_press_key",
        "browser_wait_for",
        "browser_tabs",
        "browser_navigate_back",
        "browser_take_screenshot",
    }
)
BROWSER_OBSERVATIONS = frozenset(
    {"browser_snapshot", "browser_wait_for", "browser_take_screenshot"}
)


def browser_action_allowed(action: str, params: dict[str, Any]) -> bool:
    if action not in BROWSER_ACTIONS:
        return False
    if any(str(key).startswith("_") or key in {"filename", "files", "file_path"} for key in params):
        return False
    if action == "browser_navigate" or "url" in params:
        try:
            canonical_origin(params.get("url"))
            return True
        except (ValueError, UnicodeError):
            return False
    return True
