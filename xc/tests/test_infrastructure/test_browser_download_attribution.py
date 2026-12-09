"""Native download attribution across separately approved Chromium steps."""

from pathlib import Path

import pytest

from tests.fixtures.browser_runtime import (
    browser_executable as browser_executable,
)
from tests.fixtures.browser_runtime import (
    playwright_runtime as playwright_runtime,
)
from tests.fixtures.browser_runtime import run, text_check
from tests.fixtures.browser_runtime import website as website


@pytest.mark.parametrize("extra_step", [0, 1])
def test_one_ambiguous_step_preserves_only_independently_confirmed_download(
    website, browser_executable, tmp_path, extra_step
):
    origin, _ = website
    plan = {
        "url": origin + "/single-action-downloads",
        "steps": [
            {"action": "download", "locator": {"selector": "#two" if i == extra_step else "#one"}}
            for i in range(2)
        ],
        "verify": [text_check("#count", "2")],
    }
    result = run(plan, tmp_path, origin, browser_executable)
    assert not result["success"] and not result["verified"] and not result["retryable"]
    assert result["outcome"] == "unknown" and result["reconciliation_required"]
    assert result["error_code"] == "browser_attachment_unconfirmed"
    assert result["verification"][0]["status"] == "passed"
    assert [s["status"] for s in result["steps"]] == ["completed", "completed"]
    (artifact,) = result["artifacts"]
    assert artifact["download"] == {
        "step_index": 1 - extra_step,
        "tab": "main",
        "display_name": "a.txt",
    }
    assert Path(artifact["path"]).read_bytes() == b"one"
