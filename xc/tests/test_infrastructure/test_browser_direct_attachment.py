"""Fail-closed cases for downloads at an explicitly authorized navigation URL."""

import asyncio
import time

import pytest
from pydantic import ValidationError

from app.domain.browser_contract import parse_browser_plan
from app.infrastructure.browser import runtime
from tests.fixtures.browser_runtime import browser_executable as browser_executable
from tests.fixtures.browser_runtime import playwright_runtime as playwright_runtime
from tests.fixtures.browser_runtime import website as website


def test_only_explicit_execute_can_request_attachment():
    params = {"url": "https://example.test/report", "direct_attachment": True}
    for action, bad in (
        ("observe", params),
        ("execute", {"url": params["url"]}),
        ("execute", {**params, "screenshot": True}),
        ("execute", {**params, "steps": [], "verify": []}),
    ):
        with pytest.raises(ValidationError):
            parse_browser_plan(action, bad)


@pytest.mark.parametrize("fault", ["redirect", "origin", "revoked", "timeout", "save", "size"])
def test_unconfirmed_attachment_has_no_delivery(
    fault, website, browser_executable, tmp_path, monkeypatch
):
    from playwright.async_api import Download

    origin, state = website
    plan = {
        "url": origin + ("/status-redirect" if fault == "redirect" else "/named-a"),
        "direct_attachment": True,
    }
    calls = []

    def authorize():
        calls.append(True)
        if fault == "revoked" and len(calls) == 2:
            raise PermissionError("test authorization revoked")

    async def fail_save(self, path):
        raise OSError("test storage unavailable")

    if fault == "save":
        monkeypatch.setattr(Download, "save_as", fail_save)
    if fault == "size":
        monkeypatch.setattr(runtime, "MAX_ARTIFACT_BYTES", 2)
    result = asyncio.run(
        runtime.execute_browser_plan(
            plan,
            artifact_dir=tmp_path,
            allowed_origins=frozenset([] if fault == "origin" else [origin]),
            executable_path=browser_executable,
            before_action=authorize,
            deadline_monotonic=time.monotonic() + (-1 if fault == "timeout" else 8),
        )
    )
    assert result["success"] is False and not result["artifacts"] and not result["retryable"]
    assert "/status-404" not in state["requests"]
    if fault in {"origin", "timeout"}:
        assert not state["requests"]
    else:
        assert result["reconciliation_required"]
