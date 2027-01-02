"""Provider-independent quality, freshness and ownership contracts."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from modstore_server import research_tools as rt
from modstore_server.web_page_fetch import html_to_plain_text
from modstore_server.web_retrieval import evidence, project, ranked, variants


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    evidence.cache_clear()
    monkeypatch.setattr(rt, "_today_allowed", lambda key: (True, 1))
    monkeypatch.setenv("MODSTORE_SEARXNG_URL", "http://search.test")
    monkeypatch.setenv("MODSTORE_WEB_FETCH_PAGES", "0")
    monkeypatch.setattr("modstore_server.web_page_fetch.web_fetch_pages_enabled", lambda: False)
    yield
    evidence.cache_clear()


Q = "Python pathlib Path.glob site:docs.python.org"
ROW = {
    "title": "Python pathlib Path.glob",
    "content": "Path.glob returns matches",
    "url": "https://docs.python.org/3/library/pathlib.html",
    "engine": "docs",
    "publishedDate": "2025-01-01",
}


@pytest.mark.asyncio
async def test_parallel_rewrites_and_scoped_coalescing(monkeypatch):
    started = []
    ready = asyncio.Event()
    requests = variants(Q)
    assert len(requests) > 1 and all("site:docs.python.org" in q for q in requests)

    async def provider(q, max_results):
        started.append(q)
        if len(started) == len(requests):
            ready.set()
        await asyncio.wait_for(ready.wait(), 1)
        return [ROW, ROW, {**ROW, "url": "https://docs.python.org.other.example/fake"}]

    monkeypatch.setattr(rt, "searxng_search", provider)

    async def get(uid=7):
        return await rt.fetch_web_search_context_pack(query=Q, user_id=uid)

    a, b = await asyncio.gather(get(), get())
    assert a == b and a["ok"] and len(started) == len(requests)
    assert len(a["sources"]) == 1 and a["sources"][0]["engine"] == "docs"
    assert a["sources"][0]["published"] == "2025-01-01"
    assert ROW["url"] in a["context_pack"] and a["sources"][0]["excerpt"] in a["context_pack"]
    await get()
    assert len(started) == len(requests)
    await get(9)
    assert len(started) == 2 * len(requests)
    monkeypatch.setattr(rt, "_today_allowed", lambda key: (False, 2))
    assert (await get())["error"] == "rate_limited"


@pytest.mark.asyncio
async def test_zero_results_are_not_success_or_cached(monkeypatch):
    search = AsyncMock(return_value=[])
    monkeypatch.setattr(rt, "searxng_search", search)
    free = AsyncMock()
    monkeypatch.setattr(rt, "_web_search_free_tier", free)
    first = await rt.fetch_web_search_context_pack(query=Q, user_id=7)
    assert not first["ok"] and not first["sources"] and not first["context_pack"]
    search.return_value = [ROW]
    assert (await rt.fetch_web_search_context_pack(query=Q, user_id=7))["ok"]
    agent = await rt.internet_search_tool(Q)
    assert agent["sources"][0]["url"] == ROW["url"] and agent["text"] == agent["context_pack"]
    free.assert_not_awaited()


def test_deep_body_and_citations_match_the_budget():
    body = (
        "<nav>wrong menu</nav><article>"
        + "<p>Different paragraph of background information.</p>" * 200
    )
    body += "<p>Path.glob returns matches for a path pattern in Python pathlib.</p></article>"
    excerpt = html_to_plain_text(body, max_chars=560, query=Q)
    assert "Path.glob" in excerpt and "wrong menu" not in excerpt
    rows = ranked(
        Q, [{**ROW, "url": "https://docs.python.org", "title": "Python", "content": ""}, ROW], 5
    )
    assert rows[0]["url"] == ROW["url"]
    row = {**ROW, "page_content": "abcdef" * 350}
    pack = project([row, row], "docs", "now", 500)
    assert len(pack["context_pack"]) <= 500 and len(pack["sources"]) == 1


@pytest.mark.asyncio
async def test_timeout_in_one_variant_does_not_discard_another(monkeypatch):
    async def provider(q, max_results):
        if q == Q:
            raise TimeoutError
        return [ROW]

    monkeypatch.setattr(rt, "searxng_search", provider)
    assert (await rt.fetch_web_search_context_pack(query=Q, user_id=8))["ok"]


@pytest.mark.asyncio
async def test_scoped_site_index_and_single_failed_provider(monkeypatch):
    from modstore_server import web_page_fetch as fetch
    from modstore_server.web_retrieval import retrieve

    seed = {"url": "https://docs.python.org/index", "title": "Python", "content": "Home"}
    monkeypatch.setattr(rt, "searxng_search", AsyncMock(return_value=[seed]))
    monkeypatch.setattr(fetch, "web_fetch_pages_enabled", lambda: True)

    async def read(url, *, local_links, **kw):
        assert url == seed["url"]
        html = '<a href="/library/pathlib.html">Python pathlib Path.glob</a><a href="//elsewhere.test/other">Python pathlib Path.glob</a>'
        return html_to_plain_text(html, max_chars=500, local_links=local_links), None

    monkeypatch.setattr(fetch, "fetch_page_text", read)
    rows, engine, _ = await retrieve(Q, 4)
    assert engine == "searxng"
    assert [row["url"] for row in rows] == ["https://docs.python.org/library/pathlib.html"]


@pytest.mark.asyncio
async def test_overview_cannot_substitute_for_named_method(monkeypatch):
    result = {**ROW, "title": "Python pathlib", "content": "Python pathlib tutorial"}
    monkeypatch.setattr(rt, "searxng_search", AsyncMock(return_value=[result]))
    assert not (await rt.fetch_web_search_context_pack(query=Q, user_id=7))["ok"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("failure", "reason"), [
    ([], "no_candidates"),
    (TimeoutError("not public"), "provider_timeout"),
    (OSError("do not expose sensitive upstream details"), "provider_unavailable"),
    (ValueError("unknown origin"), "provider_unknown_response"),
    ([{"url":"https://elsewhere.test/search", "title":"irrelevant", "content":"irrelevant"}],
      "no_matching_sources"),
])
async def test_search_failure_reason_is_observed_and_safe(monkeypatch, failure, reason):
    provider = AsyncMock(side_effect=failure if isinstance(failure, Exception) else None,
                         return_value=failure if isinstance(failure,list) else [])
    monkeypatch.setattr(rt, "searxng_search", provider)
    result = await rt.fetch_web_search_context_pack(query="French public archive catalogue site:archives.example", user_id=7)
    assert not result["ok"] and result["error"] == reason
    assert not result["sources"] and not result["context_pack"]
    assert "sensitive" not in str(result) and "not public" not in str(result)


@pytest.mark.asyncio
async def test_multi_topic_page_does_not_promote_single_brand(monkeypatch):
    query = "Arctic permafrost thaw carbon feedback"
    candidate = {"url":"https://example.org/region", "title":"Arctic permafrost thaw carbon feedback",
                 "content":"Arctic region and ice."}
    monkeypatch.setattr(rt,"searxng_search",AsyncMock(return_value=[candidate]))
    result=await rt.fetch_web_search_context_pack(query=query,user_id=7)
    assert not result["ok"] and result["error"]=="no_attributable_passage"
    candidate["content"]="Arctic permafrost thaw increases carbon emissions through a feedback process."
    assert (await rt.fetch_web_search_context_pack(query=query,user_id=7))["ok"]


@pytest.mark.asyncio
async def test_scoped_subdomain_seed_never_follows_lookalike(monkeypatch):
    from modstore_server import web_page_fetch as fetch
    lookup="public museum pottery catalog site:museum.example"
    seed={"url":"https://www.museum.example/index", "title":"Home", "content":"Welcome"}
    decoy={**seed,"url":"https://museum.example.invalid/index"}
    monkeypatch.setattr(rt,"searxng_search",AsyncMock(return_value=[decoy,seed]))
    monkeypatch.setattr(fetch,"web_fetch_pages_enabled",lambda:True)
    async def read(url, *, local_links=None, **kwargs):
        assert url.startswith("https://www.museum.example/")
        if local_links is not None:
            local_links.append({"path":"/pottery/catalog","title":"Public museum pottery catalog"})
        return "Public museum pottery catalog describes the collection.",None
    monkeypatch.setattr(fetch,"fetch_page_text",read)
    result=await rt.fetch_web_search_context_pack(query=lookup,user_id=8)
    assert result["ok"]
    assert result["sources"][0]["url"] == "https://www.museum.example/pottery/catalog"
    assert result["sources"][0]["evidence"] == "page"


@pytest.mark.asyncio
async def test_invalid_primary_passage_tries_only_permitted_backup(monkeypatch):
    monkeypatch.delenv("MODSTORE_SEARXNG_URL")
    monkeypatch.setattr(rt,"tavily_api_key",lambda:"")
    query="marine carbonate saturation chemistry"
    bad={"url":"https://example.org/about","title":query,"content":"Marine region."}
    good={"url":"https://example.org/chemistry","title":query,"content":"Marine carbonate saturation is measured by ocean chemistry."}
    monkeypatch.setattr(rt,"web_search_crawl_parallel",AsyncMock(return_value=([bad],"bing",[])))
    backup=AsyncMock(return_value=([good],None,"duckduckgo"))
    monkeypatch.setattr(rt,"_web_search_free_tier",backup)
    result=await rt.fetch_web_search_context_pack(query=query,user_id=7)
    assert result["ok"] and len(result["sources"])==1 and result["sources"][0]["url"]==good["url"]
    backup.assert_awaited_once_with(query,8)


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "payload", "expected"), [
    (200, {"results": [], "error_summary": "no usable hits"}, "no_candidates"),
    (200, {"results": [], "unresponsive_engines": [["provider", "raw detail"]]}, "provider_unknown_response"),
    (200, {"results": [], "error": "arbitrary raw message"}, "provider_unknown_response"),
    (200, {"results": "malformed"}, "provider_invalid_response"),
    (200, {"results": [{"url": {"bad": "shape"}, "title": "bad"}]}, "provider_invalid_response"),
    (202, {"results": []}, "provider_unknown_response"),
    (401, {}, "provider_rejected"),
    (403, {}, "provider_rejected"),
    (429, {}, "provider_rate_limited"),
    (503, {}, "provider_unavailable"),
    (504, {}, "provider_timeout"),
])
async def test_provider_http_boundary_diagnostics(monkeypatch, status, payload, expected):
    import httpx
    from modstore_server.infrastructure import http_clients

    # The configured aggregator is test-owned; use a real adapter and
    # synthetic HTTP transport, never an external provider or credentials.
    def response(request):
        return httpx.Response(status, json=payload, request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
        monkeypatch.setattr(http_clients, "get_external_client", lambda: client)
        result = await rt.fetch_web_search_context_pack(
            query="maritime public museum archives", user_id=27, max_results=2
        )
    assert result["ok"] is False and result["error"] == expected
    assert result["provider_outcomes"] == [expected]
    assert not result["sources"] and not result["context_pack"]
    assert "raw detail" not in str(result) and "arbitrary raw message" not in str(result)


@pytest.mark.asyncio
async def test_provider_mixed_outcomes_without_guessing(monkeypatch):
    from modstore_server.search_provider_status import ProviderFailure

    query = "marine carbonate saturation chemistry"
    async def provider(variant, max_results):
        if variant == query:
            return []
        raise ProviderFailure("provider_rate_limited")

    monkeypatch.setattr(rt, "searxng_search", provider)
    result = await rt.fetch_web_search_context_pack(query=query, user_id=27)
    assert result["error"] == "provider_mixed_outcomes"
    assert result["provider_outcomes"] == ["no_candidates", "provider_rate_limited"]


@pytest.mark.asyncio
async def test_successful_alternate_retains_safe_path_observations(monkeypatch):
    from modstore_server.search_provider_status import ProviderRows
    monkeypatch.delenv("MODSTORE_SEARXNG_URL")
    q = "marine collection archive"
    row = {"url":"https://example.org/reference","title":q,"content":"Public marine collection archive."}
    monkeypatch.setattr(rt, "web_search_crawl_parallel",
                        AsyncMock(return_value=(ProviderRows([row], ["no_candidates"]), "bing", ["no_candidates"])))
    result = await rt.fetch_web_search_context_pack(query=q, user_id=85)
    assert result["ok"] and result["provider_outcomes"] == ["no_candidates"]
