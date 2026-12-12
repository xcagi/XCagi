"""The original browser-plan validation, independent of transport lifecycle."""

from __future__ import annotations

import re
from typing import Any, get_args

from app.domain.browser_contract import (
    BrowserAction,
    BrowserConfirm,
    BrowserObserve,
    validate_download_count,
)
from app.domain.browser_policy import canonical_origin, css_selector, locator_strategy

ACTIONS = frozenset(get_args(BrowserAction))
MAX_ARTIFACT_BYTES = 25 * 1024 * 1024


def _validate_checks(checks: Any, *, required: bool = False, tabs: set[str] | None = None) -> None:
    if not isinstance(checks, list) or not int(required) <= len(checks) <= 30:
        raise ValueError("browser_verification_required")
    for check in checks:
        if not isinstance(check, dict) or check.get("kind") not in {
            "text",
            "value",
            "visible",
            "checked",
            "url",
        }:
            raise ValueError("invalid_browser_verification")
        if tabs is not None and check.get("tab", "main") not in tabs:
            raise ValueError("browser_tab_not_declared")
        if check.get("frame") is not None:
            if check["kind"] == "url":
                raise ValueError("url_check_cannot_select_frame")
            css_selector(check["frame"])
        if check["kind"] != "url" and not isinstance(check.get("locator"), dict):
            raise ValueError("browser_verification_locator_required")
        if check["kind"] != "url":
            locator_strategy(check["locator"])
        if check["kind"] == "visible":
            if check.get("expected", "true") not in {"true", "false"}:
                raise ValueError("visibility_expectation_requires_boolean_text")
        elif check["kind"] == "checked":
            if check.get("expected") not in {"true", "false"}:
                raise ValueError("checked_expectation_requires_boolean_text")
        elif not isinstance(check.get("expected"), str):
            raise ValueError("verification_expectation_requires_text")


def _validate(plan: dict[str, Any]) -> None:
    if plan.get("direct_attachment"):
        from app.domain.browser_contract import BrowserAttachment

        if plan.get("observe") or plan.get("direct_attachment") is not True:
            raise ValueError("download_requires_execute")
        BrowserAttachment.model_validate({k: v for k, v in plan.items() if k != "observe"})
        return
    if "query" in plan:
        if not plan.get("observe"):
            raise ValueError("query_requires_observe")
        BrowserObserve.model_validate({"url": plan.get("url"), "query": plan["query"]})
    steps = plan.get("steps", [])
    if not isinstance(steps, list) or len(steps) > 30:
        raise ValueError("invalid_browser_steps")
    if plan.get("observe"):
        if steps:
            raise ValueError("observation_cannot_execute_steps")
    tabs = {"main"}
    for step in steps:
        if (
            not isinstance(step, dict)
            or step.get("action") not in ACTIONS
            or not isinstance(step.get("locator"), dict)
        ):
            raise ValueError("invalid_browser_action")
        validate_download_count(step)
        locator_strategy(step["locator"])
        if step.get("frame") is not None:
            css_selector(step["frame"])
        if step.get("tab", "main") not in tabs:
            raise ValueError("browser_tab_not_declared")
        opened = step.get("open_tab")
        if opened is not None:
            if (
                step["action"] != "click"
                or not isinstance(opened, str)
                or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,31}", opened)
                or opened in tabs
                or len(tabs) >= 8
            ):
                raise ValueError("invalid_browser_popup_tab")
            tabs.add(opened)
        if "chooser_origin" in step:
            if step["action"] != "upload" or step.get("frame") or opened or step.get("confirm"):
                raise ValueError("invalid_file_chooser_scope")
            canonical_origin(step["chooser_origin"], configured=True)
        if step.get("confirm") is not None:
            if step["action"] != "click" or step.get("frame") or step.get("open_tab"):
                raise ValueError("unexpected_browser_confirm")
            BrowserConfirm.model_validate(step["confirm"])
        _validate_checks(step.get("verify", []), tabs=tabs)
        if step["action"] == "upload":
            files = step.get("files", [])
            if not isinstance(files, list) or not files:
                raise ValueError("upload_requires_resolved_files")
            for file in files:
                if not isinstance(file, dict) or not isinstance(file.get("buffer"), bytes):
                    raise ValueError("upload_requires_resolved_bytes")
                name = file.get("name", "")
                if not name or "/" in name or "\\" in name:
                    raise ValueError("invalid_upload_name")
            if sum(len(file["buffer"]) for file in files) > MAX_ARTIFACT_BYTES:
                raise ValueError("upload_too_large")
    if not plan.get("observe"):
        _validate_checks(plan.get("verify"), required=True, tabs=tabs)
