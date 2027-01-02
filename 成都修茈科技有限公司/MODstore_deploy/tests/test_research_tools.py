"""research_tools 配额与 duty_roster 编制."""

from __future__ import annotations

from datetime import date
from urllib.parse import parse_qs, urlparse

import httpx
import pytest


def test_duty_roster_matrix_matches_aggregated_ids() -> None:
    """同一 owner 可承担多个区域；区域内唯一，聚合去重且退休身份不复活。"""
    from modstore_server import duty_roster as dr

    flat: list[str] = []
    for area, block in dr.YUANGON_AREAS.items():
        ids = block.get("ids")
        assert isinstance(ids, list) and ids
        assert all(
            isinstance(employee, str) and employee.strip() == employee and employee
            for employee in ids
        )
        assert len(ids) == len(set(ids)), f"同一区域 {area} 存在重复 owner: {ids}"
        flat.extend(ids)
    assert flat, "YUANGON_AREAS 应至少包含一个编制 id"
    assert dr.all_planned_employee_ids() == frozenset(flat)
    assert set(flat).isdisjoint(dr.RETIRED_DUTY_EMPLOYEE_IDS)
    assert set(dr.MANAGEMENT_SKILL_OWNERS.values()).issubset(flat)


def test_digest_bucket_cap_respected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MODSTORE_DIGEST_RESEARCH_CAP", "2")
    from modstore_server import research_tools as rt

    rt._counters.clear()
    assert rt._today_allowed("bucket:daily_digest")[0] is True
    assert rt._today_allowed("bucket:daily_digest")[0] is True
    assert rt._today_allowed("bucket:daily_digest")[0] is False


def test_user_bucket_independent_of_digest(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MODSTORE_DIGEST_RESEARCH_CAP", "1")
    monkeypatch.setenv("MODSTORE_RESEARCH_DAILY_CAP", "5")
    from modstore_server import research_tools as rt

    rt._counters.clear()
    assert rt._today_allowed("bucket:daily_digest")[0] is True
    assert rt._today_allowed("bucket:daily_digest")[0] is False
    rt._counters["user:7"] = (date.today(), 0)
    assert rt._today_allowed("user:7")[0] is True


def test_workbench_research_reexports_build() -> None:
    from modstore_server.workbench_research import build_research_context

    assert callable(build_research_context)


def test_tavily_api_key_accepts_tvly_alias(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MODSTORE_WEB_SEARCH_USE_TAVILY", "1")
    monkeypatch.delenv("MODSTORE_TAVILY_API_KEY", raising=False)
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.setenv("TVLY_API_KEY", "tvly-dev-test")
    from modstore_server import research_tools as rt

    assert rt.tavily_api_key() == "tvly-dev-test"


@pytest.mark.asyncio
async def test_ddg_fallback_retries_alternate_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from modstore_server import research_tools as rt
    from modstore_server.infrastructure import http_clients

    class _FakeClient:
        def __init__(self) -> None:
            self.calls: list[str] = []

        async def get(self, url: str, **kwargs):  # type: ignore[no-untyped-def]
            self.calls.append(url)
            req = httpx.Request("GET", url)
            parsed = urlparse(url)
            endpoint = (parsed.scheme, parsed.netloc, parsed.path)
            if endpoint == ("https", "duckduckgo.com", "/html/"):
                raise httpx.ConnectTimeout("primary blocked")
            if endpoint == ("https", "html.duckduckgo.com", "/html/"):
                html = """
                <a class="result__a" href="https://duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com">Example</a>
                <div class="result__snippet">hello world</div>
                """
                return httpx.Response(200, request=req, text=html)
            return httpx.Response(200, request=req, text="")

    fake = _FakeClient()
    monkeypatch.setattr(http_clients, "get_external_client", lambda: fake)

    out = await rt.duckduckgo_html_search("hello", max_results=5)
    assert out and out[0]["url"] == "https://example.com"
    assert any(
        (parsed.scheme, parsed.netloc, parsed.path) == ("https", "html.duckduckgo.com", "/html/")
        and parse_qs(parsed.query) == {"q": ["hello"]}
        for parsed in map(urlparse, fake.calls)
    )


def test_request_error_fragment_falls_back_to_exception_type() -> None:
    from modstore_server import research_tools as rt

    class _Quiet(Exception):
        def __str__(self) -> str:
            return ""

    assert rt._request_error_fragment(_Quiet()) == "_Quiet"


def test_ddg_result_url_uses_exact_hostname_boundary() -> None:
    from modstore_server import research_tools as rt

    redirected = "https://html.duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fsafe"
    lookalike = "https://duckduckgo.com.evil.example/l/?uddg=https%3A%2F%2Fexample.com%2Funsafe"

    assert rt.ddg_result_url(redirected) == "https://example.com/safe"
    assert rt.ddg_result_url(lookalike) == lookalike
    assert rt.is_duckduckgo_host("duckduckgo.com") is True
    assert rt.is_duckduckgo_host("html.duckduckgo.com.") is True
    assert rt.is_duckduckgo_host("duckduckgo.com.evil.example") is False


@pytest.mark.asyncio
async def test_web_search_free_tier_uses_searx_when_ddg_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from modstore_server import research_tools as rt
    from modstore_server.infrastructure import http_clients

    monkeypatch.setenv("MODSTORE_SEARXNG_URL", "https://sx.test")

    class _FakeClient:
        def __init__(self) -> None:
            self.calls: list[str] = []

        async def get(self, url: str, **kwargs):  # type: ignore[no-untyped-def]
            self.calls.append(url)
            req = httpx.Request("GET", url)
            parsed = urlparse(url)
            endpoint = (parsed.scheme, parsed.netloc, parsed.path)
            if endpoint in {
                ("https", "duckduckgo.com", "/html/"),
                ("https", "html.duckduckgo.com", "/html/"),
                ("https", "lite.duckduckgo.com", "/lite/"),
            }:
                return httpx.Response(200, request=req, text="<html></html>")
            if endpoint == ("https", "sx.test", "/search"):
                assert kwargs["params"]["q"] == "q"
                payload = {
                    "results": [
                        {
                            "title": "Hi",
                            "url": "https://example.org/x",
                            "content": "snippet",
                        },
                    ]
                }
                return httpx.Response(200, request=req, json=payload)
            return httpx.Response(404, request=req)

    fake = _FakeClient()
    monkeypatch.setattr(http_clients, "get_external_client", lambda: fake)

    results, err, via = await rt._web_search_free_tier("q", max_results=5)
    assert err is None
    assert results.observed == ("provider_unknown_response",)
    assert via == "searxng"
    assert results and results[0]["url"] == "https://example.org/x"
    assert any(
        (parsed.scheme, parsed.netloc, parsed.path) == ("https", "sx.test", "/search")
        for parsed in map(urlparse, fake.calls)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "html", "expected"), [
    (200, '<html><div class="no-results">Empty</div></html>', "no_candidates"),
    (200, '<html><div>Unrecognized landing page</div></html>', "provider_unknown_response"),
    (202, '<html>Unverified response</html>', "provider_unknown_response"),
    (403, '<html>Denied</html>', "provider_rejected"),
    (429, '<html>Rate limited</html>', "provider_rate_limited"),
    (503, '<html>Unavailable</html>', "provider_unavailable"),
])
async def test_ddg_http_boundary_and_wrapper(monkeypatch, status, html, expected):
    from modstore_server.infrastructure import http_clients
    from modstore_server import research_tools as rt
    monkeypatch.delenv("MODSTORE_SEARXNG_URL", raising=False)
    seen = []

    def response(request):
        seen.append(request.url.host)
        return httpx.Response(status, text=html, request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
        monkeypatch.setattr(http_clients, "get_external_client", lambda: client)
        rows, errors, _ = await rt._web_search_free_tier("museum archive", max_results=3)
    assert not rows and errors == [expected]
    if status in (202, 403, 429):
        assert len(seen) == 1  # an explicit rejection is not retried through another host


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "html", "expected"), [
    (200, '<html><li class="b_no">Empty</li></html>', "no_candidates"),
    (200, '<html>Unknown response</html>', "provider_unknown_response"),
    (403, '<html>Denied</html>', "provider_rejected"),
    (429, '<html>Rate limited</html>', "provider_rate_limited"),
])
async def test_bing_http_boundary_survives_crawl_wrapper(monkeypatch, status, html, expected):
    from modstore_server import research_tools as rt
    real_client = httpx.AsyncClient

    def response(request):
        if request.url.path == "/":
            return httpx.Response(200, text="<html>Home</html>", request=request)
        return httpx.Response(status, text=html, request=request)

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: real_client(
        transport=httpx.MockTransport(response), **kwargs))
    monkeypatch.setattr(rt, "web_crawl_engines_from_env", lambda: ["bing"])
    rows, _, errors = await rt.web_search_crawl_parallel("museum collection", max_results=3)
    assert rows == [] and errors == [expected]


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "body", "expected"), [
    (200, '{"results":[]}', None),
    (200, '{"results":null}', "provider_invalid_response"),
    (200, '<html>Unrecognized</html>', "provider_invalid_response"),
    (429, '{"error":"unverified provider detail"}', "provider_rate_limited"),
    (401, '{"error":"unverified provider detail"}', "provider_rejected"),
])
async def test_tavily_http_boundary_does_not_expose_provider_body(monkeypatch, status, body, expected):
    from modstore_server.infrastructure import http_clients
    from modstore_server.search_provider_status import ProviderFailure
    from modstore_server import research_tools as rt

    monkeypatch.setattr(rt, "tavily_api_key", lambda: "synthetic-unused-key")
    def response(req):
        return httpx.Response(status, text=body, request=req)

    async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
        monkeypatch.setattr(http_clients, "get_external_client", lambda: client)
        if expected is None:
            assert await rt.tavily_search("marine archives") == []
        else:
            with pytest.raises(ProviderFailure) as failure:
                await rt.tavily_search("marine archives")
            assert failure.value.code == expected and str(failure.value) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(("sequence", "expected_rows", "observed", "calls"), [
    (["empty", "hit"], True, ["no_candidates"], 2),
    (["empty", "empty", "empty"], False, ["no_candidates"], 3),
    (["empty", 503, "empty"], False, ["no_candidates", "provider_unavailable"], 3),
    (["empty", 403, "hit"], False, ["no_candidates", "provider_rejected"], 2),
    (["empty", 429, "hit"], False, ["no_candidates", "provider_rate_limited"], 2),
    ([404, "hit"], False, ["provider_rejected"], 1),
])
async def test_ddg_bounded_paths_respect_empty_and_explicit_stop(monkeypatch, sequence, expected_rows, observed, calls):
    from modstore_server.infrastructure import http_clients
    from modstore_server import research_tools as rt

    monkeypatch.delenv("MODSTORE_SEARXNG_URL", raising=False)
    seen = []
    hit = '<a class="result__a" href="https://example.org/reference">Marine collection</a>'
    empty = '<html><div class="no-results">Empty</div></html>'

    def response(request):
        value = sequence[len(seen)]
        seen.append(request.url.host)
        if value == "empty":
            return httpx.Response(200, text=empty, request=request)
        if value == "hit":
            return httpx.Response(200, text=hit, request=request)
        return httpx.Response(value, text="synthetic opaque response", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
        monkeypatch.setattr(http_clients, "get_external_client", lambda: client)
        rows, evidence, _ = await rt._web_search_free_tier("marine collection", max_results=3)
    assert bool(rows) is expected_rows
    assert evidence == observed
    assert len(seen) == calls


@pytest.mark.asyncio
@pytest.mark.parametrize(("mode", "first", "second", "expected", "calls"), [
    ("auto", "empty", "hit", "hit", ["edge", "http"]),
    ("auto", "empty", "empty", "no_candidates", ["edge", "http"]),
    ("auto", "empty", 503, "provider_mixed_outcomes", ["edge", "http"]),
    ("auto", 403, "hit", "provider_rejected", ["edge"]),
    ("auto", 429, "hit", "provider_rate_limited", ["edge"]),
    ("auto", "empty", 429, "provider_rate_limited", ["edge", "http"]),
    ("edge", "empty", "hit", "no_candidates", ["edge"]),
    ("http", "hit", "empty", "no_candidates", ["http"]),
])
async def test_bing_modes_respect_empty_and_explicit_stop(monkeypatch, mode, first, second, expected, calls):
    from modstore_server import bing_web_search as bing
    from modstore_server.search_provider_status import ProviderFailure, http_failure

    seen = []
    def answer(engine, value):
        seen.append(engine)
        if value == "empty":
            return '<html><li class="b_no">Empty</li></html>'
        if value == "hit":
            return '<li class="b_algo"><h2><a href="https://example.org/reference">Marine collection</a></h2></li>'
        raise http_failure(value)

    async def edge(*args, **kwargs):
        return answer("edge", first)
    async def http(*args, **kwargs):
        return answer("http", second)
    monkeypatch.setattr(bing, "_fetch_bing_html_via_edge", edge)
    monkeypatch.setattr(bing, "_fetch_bing_html", http)
    if expected in ("hit", "no_candidates"):
        rows = await bing.bing_html_search("marine collection", browser=mode)
        assert bool(rows) is (expected == "hit")
        assert rows.observed == ("no_candidates",)
    else:
        with pytest.raises(ProviderFailure) as failure:
            await bing.bing_html_search("marine collection", browser=mode)
        assert failure.value.code == expected
        if first == "empty":
            assert "no_candidates" in failure.value.observed
    assert seen == calls


@pytest.mark.asyncio
async def test_provider_refusal_does_not_switch_to_other_free_entry(monkeypatch):
    from modstore_server import research_tools as rt
    from modstore_server.search_provider_status import ProviderFailure

    async def denied(*args, **kwargs):
        raise ProviderFailure("provider_rejected", stop=True)
    async def forbidden(*args, **kwargs):
        pytest.fail("refused source routed through alternate free entry")
    monkeypatch.setattr(rt, "duckduckgo_html_search", denied)
    monkeypatch.setattr(rt, "searxng_instance_url", lambda: "https://test.invalid")
    monkeypatch.setattr(rt, "searxng_search", forbidden)
    assert await rt._web_search_free_tier("marine collection", 3) == ([], ["provider_rejected"], "")


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["home", "search"])
@pytest.mark.parametrize("status", [403, 429])
async def test_edge_document_refusal_does_not_trigger_internal_navigation(monkeypatch, phase, status):
    import sys
    from types import SimpleNamespace
    from modstore_server import bing_web_search as bing
    from modstore_server.search_provider_status import ProviderFailure

    from unittest.mock import AsyncMock, MagicMock

    page = MagicMock(gotos=[], main_frame=object())
    closed = []

    def emit(code):
        event, callback = page.on.call_args.args
        assert event == "response"
        callback(SimpleNamespace(status=code, frame=page.main_frame,
                                 request=SimpleNamespace(is_navigation_request=lambda: True)))

    def navigate(url, **kwargs):
        page.gotos.append(url)
        emit(status if phase == "home" else 200)

    page.goto = AsyncMock(side_effect=navigate)
    page.wait_for_load_state = AsyncMock()
    page.wait_for_selector = AsyncMock(side_effect=pytest.fail.Exception("provider refusal must stop before waiting for another search"))
    box = page.locator.return_value.first
    box.wait_for, box.click, box.fill = AsyncMock(), AsyncMock(), AsyncMock()
    box.press = AsyncMock(side_effect=lambda _: emit(status))
    browser = AsyncMock()
    browser.new_context.return_value.new_page.return_value = page
    browser.close.side_effect = lambda: closed.append(True)
    context = MagicMock()
    context.__aenter__.return_value.chromium.launch = AsyncMock(return_value=browser)
    monkeypatch.setitem(sys.modules, "playwright.async_api", SimpleNamespace(async_playwright=lambda: context))
    with pytest.raises(ProviderFailure) as failure:
        await bing._fetch_bing_html_via_edge("marine collection")
    assert failure.value.code == ("provider_rejected" if status == 403 else "provider_rate_limited")
    assert len(page.gotos) == 1 and closed == [True]
