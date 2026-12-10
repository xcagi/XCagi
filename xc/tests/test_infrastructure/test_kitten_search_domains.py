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
