"""Decoded response checks independent of Chromium availability."""
import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.infrastructure.browser import runtime


@pytest.mark.parametrize("size", [None, "1", "00002", "2"])
@pytest.mark.parametrize("actual", [0, 2, 3])
def test_actual_response_size_is_checked_without_refetch(monkeypatch, size, actual):
    monkeypatch.setattr(runtime, "MAX_ARTIFACT_BYTES", 2)
    headers = {} if size is None else {"content-length": size}
    response = SimpleNamespace(headers=headers, body=AsyncMock(return_value=b"x" * actual))
    check = runtime._check_response_size(response, time.monotonic() + 3)
    if actual > 2:
        with pytest.raises(runtime.BrowserPolicyError, match="browser_response_size_limit"):
            asyncio.run(check)
    else:
        asyncio.run(check)
    response.body.assert_awaited_once_with()


@pytest.mark.parametrize("size", ["", "-1", "1.5", "3", "2,2", "9" * 5000])
def test_invalid_or_excessive_size_refuses_before_body(monkeypatch, size):
    monkeypatch.setattr(runtime, "MAX_ARTIFACT_BYTES", 2)
    response = SimpleNamespace(headers={"content-length": size}, body=AsyncMock())
    with pytest.raises(runtime.BrowserPolicyError, match="browser_response_size_limit"):
        asyncio.run(runtime._check_response_size(response, time.monotonic() + 3))
    response.body.assert_not_awaited()


def test_response_inspection_honors_deadline_and_cancellation():
    response = SimpleNamespace(headers={}, body=AsyncMock(side_effect=asyncio.CancelledError))
    with pytest.raises(TimeoutError):
        asyncio.run(runtime._check_response_size(response, time.monotonic() - 1))
    response.body.assert_not_awaited()
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(runtime._check_response_size(response, time.monotonic() + 3))


@pytest.mark.parametrize("length", [25, 26])
def test_default_limit_applies_to_decoded_bytes(length):
    headers = {"content-encoding": "gzip", "content-length": "26528"}
    response = SimpleNamespace(headers=headers, body=AsyncMock(return_value=b"x" * (length * 1024**2)))
    check = runtime._check_response_size(response, time.monotonic() + 3)
    if length == 25:
        asyncio.run(check)
    else:
        with pytest.raises(runtime.BrowserPolicyError, match="browser_response_size_limit"):
            asyncio.run(check)
