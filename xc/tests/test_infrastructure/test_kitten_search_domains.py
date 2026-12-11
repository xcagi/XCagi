"""User-selected domain restrictions use the normal search and reply paths."""

from __future__ import annotations

import json

import httpx
import pytest

from app.application.kitten_planner_context import (
    enrich_kitten_analyzer_runtime,
    kitten_reply_attachments,
)
from app.domain.context.session_context import _format_kitten_runtime_for_llm
from app.domain.shared_services.conversation.context import ContextMixin
from app.infrastructure.web_search import kitten_web_search, service


@pytest.fixture
def provider(monkeypatch):
    requests = []
    results = []

    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"results": results})

    client = httpx.AsyncClient
    transport = httpx.MockTransport(respond)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=transport, **kw))
    monkeypatch.setenv("WEB_SEARCH_PROVIDER", "auto")
    monkeypatch.setenv("TAVILY_API_KEY", "fixture")
    monkeypatch.setenv("SERPAPI_API_KEY", "fixture")
    monkeypatch.setattr(service, "_rate_buckets", {})
    return requests, results


@pytest.mark.asyncio
@pytest.mark.parametrize("consumer", ["planner", "conversation"])
async def test_scope_reaches_provider_and_only_matching_sources_reach_reply(provider, consumer):
    requests, results = provider
    urls = [
        "https://notexample.com/a",
        "https://example.com.invalid/b",
        "https://example.com@elsewhere.org/",
        "https://different.com@sub.example.com/",
        "https://example.com:wrong/",
        "ftp://example.com/",
        "https://example.com\\@outside.org",
        "https://[invalid",
        "https://example.com/a",
        "https://DOCS.example.com/b",
        "https://xn--bcher-kva.de/book",
    ]
    results.extend(
        {"url": url, "content": "outside" if i < 8 else "inside"} for i, url in enumerate(urls)
    )
    source = {
        "kitten_analyzer": True,
        "kitten_web_search": True,
        "kitten_search_domains": ["Example.COM.", "example.com", "bücher.de"],
        "web_search_results": [{"url": "https://stale.example/"}],
        "web_search_error": "old",
        "web_search_meta": {"provider": "old"},
    }
    if consumer == "planner":
        context = await enrich_kitten_analyzer_runtime(source, "standards")
    else:
        context = await ContextMixin()._enrich_kitten_web_search_if_needed(source, "standards", "u")
    assert context is not None and "web_search_error" not in context
    assert len(requests) == 1
    assert requests[0]["include_domains_mode"] == "restrict"
    assert requests[0]["include_domains"] == ["example.com", "xn--bcher-kva.de"]
    assert requests[0]["query"] == "standards"
    attachments = kitten_reply_attachments(context)
    assert [h["url"] for h in attachments["web_search_results"]] == urls[-3:]
    assert attachments["web_search_meta"]["scope"] == {
        "status": "matched",
        "requested": ["example.com", "xn--bcher-kva.de"],
        "used": ["example.com", "docs.example.com", "xn--bcher-kva.de"],
    }
    prompt = _format_kitten_runtime_for_llm(context)
    assert prompt and "inside" in prompt and "outside" not in prompt and "stale" not in prompt
    assert source["web_search_error"] == "old"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        ["a.io"] * 6,
        "a.org",
        [5],
        ["*"],
        ["http://x.org"],
        ["x.org:443"],
        ["x.org/"],
        ["127.0.0.1"],
        ["x..org"],
        ["x.org", ""],
    ],
)
async def test_invalid_explicit_scope_never_becomes_unrestricted(provider, bad):
    requests, _ = provider
    result = await kitten_web_search("query", include_domains=bad)
    assert not result["success"] and not result["hits"]
    assert result["scope"]["status"] == "invalid" and requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["auto", "serpapi", "serp"])
async def test_unsupported_provider_never_falls_back(provider, monkeypatch, name):
    requests, _ = provider
    monkeypatch.setenv("WEB_SEARCH_PROVIDER", name)
    monkeypatch.delenv("TAVILY_API_KEY")
    result = await kitten_web_search("query", include_domains=["example.com"])
    assert not result["success"] and result["scope"]["status"] == "unsupported"
    assert not requests


@pytest.mark.asyncio
async def test_no_match_limited_search_and_offline_drop_stale_results(provider):
    requests, results = provider
    results.append({"url": "https://elsewhere.example/old"})
    source = {
        "kitten_analyzer": True,
        "kitten_web_search": True,
        "kitten_session_id": "one",
        "kitten_search_domains": ["example.org"],
        "web_search_results": results,
    }
    context = await enrich_kitten_analyzer_runtime(source, "query")
    assert context["web_search_meta"]["scope"]["status"] == "no_match"
    assert "未返回" in context["web_search_error"] and context["web_search_results"] == []
    service._rate_buckets["one"] = [service.time.time()] * service._RATE_MAX_PER_USER
    limited = await enrich_kitten_analyzer_runtime(source, "query")
    assert "频繁" in limited["web_search_error"] and limited["web_search_results"] == []
    disabled = await enrich_kitten_analyzer_runtime({**source, "kitten_web_search": False}, "query")
    assert "web_search_results" not in disabled and "kitten_search_domains" not in disabled
    assert len(requests) == 1
    ordinary = await kitten_web_search("query", user_key="other")
    assert ordinary["hits"][0]["url"] == results[0]["url"]
    assert "include_domains" not in requests[-1] and "scope" not in ordinary


@pytest.mark.asyncio
@pytest.mark.parametrize("consumer", ["planner", "conversation"])
@pytest.mark.parametrize("name", ["tavily", "serpapi"])
async def test_invalid_provider_envelopes_are_not_empty_success(monkeypatch, consumer, name):
    key = "organic_results" if name == "serpapi" else "results"
    link = "link" if name == "serpapi" else "url"
    invalid = [
        [],
        {},
        {"error": "upstream-detail"},
        {key: None},
        {key: False},
        {key: 1},
        {key: {}},
        {key: "wrong"},
        {key: [], "error": "upstream-detail"},
    ]
    if name == "serpapi":
        invalid.append({key: [], "search_metadata": {"status": "Error"}})
    pending = [*invalid, {key: []}, {key: [{link: "https://example.org/ok"}]}]
    seen = []

    def respond(request):
        seen.append(request.method)
        if name == "tavily":
            assert json.loads(request.content)["include_domains"] == ["example.org"]
        return httpx.Response(200, json=pending.pop(0))

    client = httpx.AsyncClient
    transport = httpx.MockTransport(respond)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=transport, **kw))
    monkeypatch.setenv("WEB_SEARCH_PROVIDER", name)
    monkeypatch.setenv("TAVILY_API_KEY", "fixture")
    monkeypatch.setenv("SERPAPI_API_KEY", "fixture")
    monkeypatch.setattr(service, "_rate_buckets", {})
    source = {
        "kitten_analyzer": True,
        "kitten_web_search": True,
        "kitten_session_id": "one",
        "web_search_results": [{"url": "https://stale.invalid"}],
    }
    if name == "tavily":
        source["kitten_search_domains"] = ["example.org"]

    async def search():
        if consumer == "planner":
            return await enrich_kitten_analyzer_runtime(source, "standards")
        return await ContextMixin()._enrich_kitten_web_search_if_needed(source, "standards", "one")

    for i in range(len(invalid)):
        result = await search()
        assert len(seen) == i + 1
        assert result["web_search_results"] == []
        assert result["web_search_error"] and "upstream-detail" not in str(result)
        if name == "tavily":
            assert result["web_search_meta"]["scope"]["status"] == "unavailable"
    empty = await search()
    assert empty["web_search_results"] == []
    if name == "tavily":
        assert empty["web_search_meta"]["scope"]["status"] == "no_match"
    else:
        assert "web_search_error" not in empty
    recovered = await search()
    assert recovered["web_search_results"][0]["url"] == "https://example.org/ok"
    assert "web_search_error" not in recovered and not pending
    assert len(seen) == len(invalid) + 2


@pytest.mark.asyncio
async def test_serpapi_explicit_empty_search_without_organic_array(monkeypatch):
    httpx_client = httpx.AsyncClient
    monkeypatch.setenv("SERPAPI_API_KEY", "fixture")
    monkeypatch.setattr(service, "_rate_buckets", {})
    monkeypatch.setenv("WEB_SEARCH_PROVIDER", "serpapi")
    reply = {
        "search_metadata": {"status": "Success"},
        "search_information": {"organic_results_state": "Fully empty"},
        "error": "Google hasn't returned any results for this query.",
    }

    def respond(request):
        return httpx.Response(200, json=reply)

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: httpx_client(transport=httpx.MockTransport(respond), **kw),
    )
    result = await kitten_web_search("nothing", user_key="one")
    assert result["success"] and result["hits"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("name,scoped", [("tavily", False), ("tavily", True), ("serpapi", False)])
@pytest.mark.parametrize(
    "bad", [123, {}, {"link": 1, "url": 1}, {"link": {}, "url": {}}, "ftp", "port", "credentials"]
)
async def test_malformed_result_members_do_not_become_empty_success(
    monkeypatch, caplog, name, scoped, bad
):
    key = "results" if name == "tavily" else "organic_results"
    field = "url" if name == "tavily" else "link"
    malformed_urls = {
        "ftp": "ftp://example.org/a",
        "port": "https://example.org:0/a",
        "credentials": "https://user@example.org/a",
    }
    if isinstance(bad, str):
        bad = {field: malformed_urls[bad]}
    healthy = {field: "https://example.org/ok"}
    pending = [[bad], [bad, healthy], [], [healthy]]
    seen = []

    def respond(request):
        seen.append(request.method)
        return httpx.Response(200, json={key: pending.pop(0)})

    client = httpx.AsyncClient
    transport = httpx.MockTransport(respond)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=transport, **kw))
    monkeypatch.setenv("WEB_SEARCH_PROVIDER", name)
    monkeypatch.setenv("TAVILY_API_KEY", "fixture")
    monkeypatch.setenv("SERPAPI_API_KEY", "fixture")
    monkeypatch.setattr(service, "_rate_buckets", {})
    kwargs = {"include_domains": ["example.org"]} if scoped else {}
    rejected = await service.kitten_web_search("query", **kwargs)
    assert not rejected["success"] and rejected["hits"] == []
    assert "未取得可核对的结果" in rejected["message"]
    if scoped:
        assert rejected["scope"]["status"] == "unavailable"
    mixed = await service.kitten_web_search("query", **kwargs)
    assert mixed["success"] and [h["url"] for h in mixed["hits"]] == [healthy[field]]
    assert "discarded 1 malformed result members" in caplog.text
    empty = await service.kitten_web_search("query", **kwargs)
    assert empty["success"] and empty["hits"] == []
    if scoped:
        assert empty["scope"]["status"] == "no_match"
    recovered = await service.kitten_web_search("query", **kwargs)
    assert recovered["success"] and len(recovered["hits"]) == 1
    assert len(seen) == 4 and not pending


@pytest.mark.asyncio
async def test_scope_distinguishes_outside_sources_from_malformed_members(provider):
    requests, results = provider
    results.append({"url": "https://elsewhere.org/a"})
    outside = await service.kitten_web_search("query", include_domains=["example.org"])
    assert outside["success"] and outside["scope"]["status"] == "no_match"
    results.append({"url": "not-a-url"})
    mixed = await service.kitten_web_search("query", include_domains=["example.org"])
    assert not mixed["success"] and mixed["scope"]["status"] == "unavailable"
    assert not mixed["hits"] and len(requests) == 2
