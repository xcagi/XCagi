"""Real Chromium navigation contracts shared by the two original adapters."""

import pytest

from tests.fixtures.browser_runtime import browser_executable as browser_executable
from tests.fixtures.browser_runtime import playwright_runtime as playwright_runtime
from tests.fixtures.browser_runtime import run, text_check
from tests.fixtures.browser_runtime import website as website


@pytest.mark.parametrize("adapter", ["agent", "computer"])
@pytest.mark.parametrize("old", [1, 2])
def test_explicit_empty_query_redirect_clears_original_query(
    website, browser_executable, tmp_path, adapter, old
):
    origin, state = website
    first_path = f"/empty-query?old={old}"
    url = origin + first_path
    if adapter == "computer":
        from app.desktop_automation.computer_browser import PlaywrightComputer

        result = PlaywrightComputer((origin,), executable_path=browser_executable).execute(
            [{"action": "navigate", "url": url}],
            {"kind": "text", "target": {"selector": "#state"}, "expected": "query cleared"},
            lambda: False,
        )
    else:
        result = run(
            {"url": url, "verify": [text_check("#state", "query cleared")]},
            tmp_path,
            origin,
            browser_executable,
        )
    assert result["success"] and result["verified"], result
    paths = [path for path in state["requests"] if path.startswith("/empty-query")]
    assert len(paths) == 2 and paths[0] == first_path
    assert paths[1] in {"/empty-query", "/empty-query?"}

@pytest.mark.parametrize("expired", [False, True])
def test_agent_redirect_rechecks_deadline_after_fetch(
    website, browser_executable, tmp_path, monkeypatch, expired
):
    from playwright.async_api import Route

    from app.infrastructure.browser import runtime

    origin, state = website
    original_fetch = Route.fetch
    original_timeout = runtime._timeout
    original_intercept = runtime.ExplicitGetNavigation.intercept
    late = False
    interceptions = []

    async def fetch(self, **kwargs):
        nonlocal late
        response = await original_fetch(self, **kwargs)
        if expired and response.status == 302:
            late = True
        return response

    def timeout(deadline):
        if late:
            raise TimeoutError("browser_deadline_exceeded")
        return original_timeout(deadline)

    def intercept(self, *args):
        interceptions.append(True)
        return original_intercept(self, *args)

    monkeypatch.setattr(Route, "fetch", fetch)
    monkeypatch.setattr(runtime, "_timeout", timeout)
    monkeypatch.setattr(runtime.ExplicitGetNavigation, "intercept", intercept)
    first = "/empty-query?old=1"
    result = run(
        {"url": origin + first, "verify": [text_check("#state", "query cleared")]},
        tmp_path,
        origin,
        browser_executable,
    )
    requests = [path for path in state["requests"] if path.startswith("/empty-query")]
    if expired:
        assert late and not interceptions
        assert requests == [first]
        assert not result["success"] and not result["retryable"]
    else:
        assert result["success"] and result["verified"]
        assert interceptions == [True]
        assert len(requests) == 2 and requests[0] == first
