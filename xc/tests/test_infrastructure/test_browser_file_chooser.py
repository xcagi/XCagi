"""Controlled attachment delivery requires live approval and an observed business result."""

import asyncio
import hashlib
import json
import time

import pytest

from app.infrastructure.browser.runtime import execute_browser_plan
from tests.fixtures.browser_runtime import browser_executable as browser_executable
from tests.fixtures.browser_runtime import playwright_runtime as playwright_runtime
from tests.fixtures.browser_runtime import text_check
from tests.fixtures.browser_runtime import website as website


@pytest.mark.parametrize(
    "case", ["approved", "wrong_origin", "revoked", "undeclared", "duplicate", "missing"]
)
def test_dynamic_file_chooser_uses_only_approved_bytes(website, browser_executable, tmp_path, case):
    origin, state = website
    data = b"controlled attachment bytes"
    step = {
        "action": "upload",
        "locator": {"selector": "#attach"},
        "chooser_origin": "https://other.example" if case == "wrong_origin" else origin,
        "files": [{"name": "proof.txt", "buffer": data}],
    }
    if case == "undeclared":
        step = {"action": "click", "locator": {"selector": "#attach"}}
    if case == "missing":
        step["locator"] = {"selector": "#state"}
    steps = [step]
    if case == "duplicate":
        step["verify"] = [text_check("#state", "received")]
        steps.append({"action": "click", "locator": {"selector": "#attach"}})
        steps.append(step)
    checks = []

    def recheck(index):
        assert index == 0
        checks.append(index)
        if case == "revoked":
            raise PermissionError("fixture artifact revoked")

    result = asyncio.run(
        execute_browser_plan(
            {
                "url": origin + "/chooser",
                "steps": steps,
                "verify": [text_check("#state", "received")],
            },
            artifact_dir=tmp_path,
            allowed_origins=frozenset([origin]),
            executable_path=browser_executable,
            deadline_monotonic=time.monotonic() + (8 if case == "missing" else 30),
            before_action=lambda: None,
            recheck_upload=recheck,
        )
    )
    assert result["verified"] is (case == "approved"), result
    assert "controlled attachment bytes" not in json.dumps(result)
    if case == "approved":
        assert state["submissions"] == [("proof.txt", hashlib.sha256(data).hexdigest())]
        assert result["steps"][0]["status"] == "completed"
        assert checks == [0]
    else:
        assert not result["success"] and not result["retryable"]
        expected = [("proof.txt", hashlib.sha256(data).hexdigest())] if case == "duplicate" else []
        assert state["submissions"] == expected
        if case == "duplicate":
            assert checks == [0]
            assert all(receipt["status"] != "completed" for receipt in result["steps"][2:])
