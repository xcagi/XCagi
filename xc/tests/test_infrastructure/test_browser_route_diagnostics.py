"""Bounded route diagnostics must not change browser admission or write recovery."""

from __future__ import annotations

import json
import socket

import pytest

from app.infrastructure.browser.runtime import BrowserPolicyError, _record_route_failure
from tests.fixtures.browser_runtime import browser_executable as browser_executable
from tests.fixtures.browser_runtime import playwright_runtime as playwright_runtime
from tests.fixtures.browser_runtime import run
from tests.fixtures.browser_runtime import website as website


@pytest.mark.parametrize(
    "error,fetching,kind",
    [
        ("policy", False, "policy_denied"),
        ("timeout", True, "fetch_timeout"),
        ("playwright_timeout", True, "fetch_timeout"),
        ("playwright_error", True, "fetch_failed"),
        ("os_error", True, "fetch_failed"),
        ("playwright_error", False, "unknown"),
        ("timeout", False, "unknown"),
        ("runtime", True, "unknown"),
    ],
)
def test_route_failure_classification(playwright_runtime, error, fetching, kind):
    errors = {
        "policy": BrowserPolicyError,
        "timeout": TimeoutError,
        "playwright_timeout": playwright_runtime.TimeoutError,
        "playwright_error": playwright_runtime.Error,
        "os_error": OSError,
        "runtime": RuntimeError,
    }
    result = {"outcome": "unknown", "reconciliation_required": True, "retryable": False}
    _record_route_failure(
        result,
        errors[error]("synthetic-secret"),
        fetching=fetching,
        playwright_timeout=playwright_runtime.TimeoutError,
        playwright_error=playwright_runtime.Error,
    )
    assert result == {
        "outcome": "unknown",
        "reconciliation_required": True,
        "retryable": False,
        "network_diagnostics": {"phase": "route", "counts": {kind: 1}, "truncated": False},
    }
    assert "synthetic-secret" not in json.dumps(result)


def test_route_failure_count_is_bounded(playwright_runtime):
    result = {}
    for _ in range(102):
        _record_route_failure(
            result,
            BrowserPolicyError("synthetic-secret"),
            fetching=False,
            playwright_timeout=playwright_runtime.TimeoutError,
            playwright_error=playwright_runtime.Error,
        )
    assert result["network_diagnostics"] == {
        "phase": "route",
        "counts": {"policy_denied": 100},
        "truncated": True,
    }


def test_route_observation_write_is_still_denied(website, browser_executable, tmp_path):
    origin, state = website
    result = run(
        {"url": origin + "/observe-post", "observe": True},
        tmp_path,
        origin,
        browser_executable,
    )
    assert result["error_code"] == "browser_policy_denied"
    assert result["network_diagnostics"]["counts"]["policy_denied"] >= 1
    assert not result["success"] and not result["retryable"]
    assert not state["submissions"]


def test_allowed_connection_failure_is_not_policy_rejection(browser_executable, tmp_path):
    with socket.socket() as refused:
        refused.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{refused.getsockname()[1]}"
        result = run(
            {"url": origin + "/?synthetic-secret=1", "observe": True},
            tmp_path,
            origin,
            browser_executable,
        )
    assert result["error_code"] == "browser_policy_denied"
    counts = result["network_diagnostics"]["counts"]
    assert counts["fetch_failed"] >= 1 and "policy_denied" not in counts
    assert "synthetic-secret" not in json.dumps(result["network_diagnostics"])
    assert not result["success"] and not result["retryable"]
    assert result["outcome"] == "failed" and not result["reconciliation_required"]
