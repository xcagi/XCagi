"""Bing 爬虫 + web_search_with_fallback（fixture，不访问真实搜索引擎）。"""

from __future__ import annotations

import subprocess
import sys
from urllib.parse import urlsplit

import pytest


def test_bing_full_query_relevance_filter() -> None:
    from modstore_server.bing_web_search import filter_results_by_full_query

    astronomy = [
        {
            "title": "太阳_百度百科",
            "url": "https://baike.baidu.com/item/太阳",
            "content": "恒星",
        },
    ]
    assert filter_results_by_full_query("太阳鸟包装有限公司", astronomy) == []
    good = [
        {
            "title": "深圳市太阳鸟展示包装有限公司",
            "url": "https://example.com",
            "content": "包装",
        }
    ]
    assert len(filter_results_by_full_query("太阳鸟包装有限公司", good)) == 1


def test_contact_company_web_search_queries() -> None:
    from modstore_server.research_tools import contact_company_web_search_queries

    short = contact_company_web_search_queries("成都修茈科技")
    assert short[0] == "成都修茈科技"
    assert "成都修茈科技 有限公司" in short
    assert any(q == "成都修茈科技 site:aiqicha.baidu.com" for q in short)
    assert any(q == "成都修茈科技 site:qcc.com" for q in short)
    full = contact_company_web_search_queries("成都修茈科技有限公司")
    assert full[0] == "成都修茈科技有限公司"
    assert any("企查查" in q for q in full)


@pytest.mark.parametrize(
    "database_path",
    [
        "data/mod_dbs/taiyangniao_pro.db",
        "mods/custom/taiyangniao-pro/mod_dbs/taiyangniao_pro.db",
        "xc/mods/custom/taiyangniao-pro/mod_dbs/taiyangniao_pro.db",
        "mods/industry/taiyangniao-pro/mod_dbs/taiyangniao_pro.db",
    ],
)
def test_contact_company_match_reads_current_and_previous_database_locations(
    tmp_path, monkeypatch, database_path
):
    import sqlite3

    from modstore_server.contact_company_match import _erp_company_names

    database = tmp_path / database_path
    database.parent.mkdir(parents=True)
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE customers (customer_name TEXT)")
        connection.execute("INSERT INTO customers VALUES (?)", ("归位验证科技有限公司",))
    monkeypatch.setenv("MODSTORE_REPO_ROOT", str(tmp_path))
    monkeypatch.delenv("XCAGI_COMPANY_MATCH_DB_PATHS", raising=False)

    assert _erp_company_names("归位验证", limit=3) == ["归位验证科技有限公司"]


@pytest.mark.parametrize("metadata_operation", ["exists", "resolve", "is_file"])
def test_contact_company_match_skips_inaccessible_optional_database_locations(
    tmp_path, monkeypatch, metadata_operation
):
    import sqlite3
    from pathlib import Path

    from modstore_server.contact_company_match import _erp_company_names

    database = tmp_path / "xc/mods/custom/taiyangniao-pro/mod_dbs/taiyangniao_pro.db"
    database.parent.mkdir(parents=True)
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE customers (customer_name TEXT)")
        connection.execute("INSERT INTO customers VALUES (?)", ("归位验证科技有限公司",))
    original_bytes = database.read_bytes()
    expected_uri = f"file:{database.resolve()}?mode=ro"
    unavailable = tmp_path / "private-legacy.db"
    unavailable.write_bytes(b"unavailable legacy database")
    monkeypatch.setenv("MODSTORE_REPO_ROOT", str(tmp_path))
    monkeypatch.setenv("XCAGI_COMPANY_MATCH_DB_PATHS", str(unavailable))
    original_metadata = getattr(Path, metadata_operation)

    def deny_optional_path(path, *args, **kwargs):
        if path == unavailable:
            raise PermissionError("optional legacy database is not accessible")
        return original_metadata(path, *args, **kwargs)

    monkeypatch.setattr(Path, metadata_operation, deny_optional_path)
    original_connect = sqlite3.connect
    attempted = []

    def read_only_connect(database_uri, *args, **kwargs):
        attempted.append((database_uri, kwargs.get("uri")))
        return original_connect(database_uri, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", read_only_connect)

    assert _erp_company_names("归位验证", limit=3) == ["归位验证科技有限公司"]
    assert attempted == [(expected_uri, True)]
    assert database.read_bytes() == original_bytes
    assert unavailable.read_bytes() == b"unavailable legacy database"


def test_contact_company_module_can_import_before_research_tools() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import modstore_server.contact_company_web_search; "
                "import modstore_server.market_auth_api"
            ),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_rank_contact_serp_rows_prefers_query_hit() -> None:
    from modstore_server.research_tools import rank_contact_serp_rows

    rows = [
        {"title": "成都市_百度百科", "url": "https://baike.baidu.com", "content": ""},
        {
            "title": "成都修茈科技有限公司 | 官网",
            "url": "https://xiu-ci.com",
            "content": "",
        },
    ]
    ranked = rank_contact_serp_rows("成都修茈科技", rows)
    assert "修茈" in ranked[0]["title"]


def test_web_search_result_titles() -> None:
    from modstore_server.research_tools import (
        clean_web_company_candidate,
        web_search_result_titles,
    )

    titles = web_search_result_titles(
        [
            {"title": "深圳市太阳鸟展示包装有限公司 - 爱企查", "url": "https://a.test"},
            {
                "title": "深圳市太阳鸟展示包装有限公司 - 水滴信用",
                "url": "https://b.test",
            },
            {"title": "其他公司有限责任公司", "url": "https://c.test"},
        ],
        limit=5,
        query="深圳太阳鸟",
    )
    assert titles == ["深圳市太阳鸟展示包装有限公司"]
    assert clean_web_company_candidate("某某贸易有限公司_百度百科", "某某") == "某某贸易有限公司"


def test_parse_bing_serp() -> None:
    from pathlib import Path

    from modstore_server.bing_web_search import parse_bing_serp_html

    html = (Path(__file__).parent / "fixtures" / "bing_serp_sample.html").read_text(
        encoding="utf-8"
    )
    out = parse_bing_serp_html(html, max_results=5)
    assert out and out[0]["url"] == "https://www.example.com/corp"


@pytest.mark.asyncio
async def test_web_search_fallback_uses_tavily_when_crawler_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from modstore_server import research_tools as rt

    async def _empty_crawl(q: str, max_results: int = 10, **kwargs):  # type: ignore[no-untyped-def]
        raise RuntimeError("captcha")

    async def _fake_tavily(q: str, max_results: int = 10):
        return [{"title": "T", "url": "https://example.com", "content": "ok"}]

    monkeypatch.setenv("MODSTORE_WEB_SEARCH_USE_TAVILY", "1")
    monkeypatch.setattr(rt, "web_crawl_engines_from_env", lambda: ["bing"])
    monkeypatch.setattr("modstore_server.bing_web_search.bing_html_search", _empty_crawl)
    monkeypatch.setattr(rt, "tavily_api_key", lambda: "k")
    monkeypatch.setattr(rt, "tavily_search", _fake_tavily)

    results, via, err = await rt.web_search_with_fallback("test", max_results=5)
    assert via == "tavily"
    assert results and results[0]["url"] == "https://example.com"
    assert err is None


@pytest.mark.asyncio
async def test_parallel_crawl_bing_only(monkeypatch: pytest.MonkeyPatch) -> None:
    from modstore_server import research_tools as rt

    async def _bing(q: str, max_results: int = 10, **kwargs):  # type: ignore[no-untyped-def]
        return [
            {"title": "A", "url": "https://a.test", "content": "1"},
            {"title": "B", "url": "https://b.test", "content": "2"},
        ]

    monkeypatch.setattr(rt, "web_crawl_engines_from_env", lambda: ["bing"])
    monkeypatch.setattr("modstore_server.bing_web_search.bing_html_search", _bing)

    results, via, errs = await rt.web_search_crawl_parallel("测试", max_results=10)
    assert not errs
    assert via == "bing"
    assert len(results) == 2


def test_web_crawl_engines_skips_baidu() -> None:
    import os

    from modstore_server import research_tools as rt

    old = os.environ.get("MODSTORE_WEB_CRAWL_ENGINES")
    try:
        os.environ["MODSTORE_WEB_CRAWL_ENGINES"] = "baidu,bing"
        assert rt.web_crawl_engines_from_env() == ["bing"]
    finally:
        if old is None:
            os.environ.pop("MODSTORE_WEB_CRAWL_ENGINES", None)
        else:
            os.environ["MODSTORE_WEB_CRAWL_ENGINES"] = old


def test_format_web_results_combined_groups_by_engine() -> None:
    from modstore_server.research_tools import format_web_results_combined

    text = format_web_results_combined(
        [
            {
                "title": "B",
                "url": "https://b.test",
                "content": "y",
                "crawl_engine": "bing",
            },
        ]
    )
    assert "Bing" in text
    urls = [
        urlsplit(line.removeprefix("URL: "))
        for line in text.splitlines()
        if line.startswith("URL: ")
    ]
    assert urls == [urlsplit("https://b.test")]


@pytest.mark.asyncio
async def test_web_search_fallback_crawler_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from modstore_server import research_tools as rt

    async def _bing(q: str, max_results: int = 10, **kwargs):  # type: ignore[no-untyped-def]
        return [{"title": "A", "url": "https://a.test", "content": ""}]

    monkeypatch.setattr(rt, "web_crawl_engines_from_env", lambda: ["bing"])
    monkeypatch.setattr("modstore_server.bing_web_search.bing_html_search", _bing)
    monkeypatch.setattr(rt, "tavily_api_key", lambda: "")

    results, via, err = await rt.web_search_with_fallback("测试", max_results=3)
    assert via == "bing"
    assert results[0]["url"] == "https://a.test"
    assert err is None


def test_contact_web_search_budget_sec(monkeypatch: pytest.MonkeyPatch) -> None:
    from modstore_server.contact_company_web_search import contact_web_search_budget_sec

    monkeypatch.delenv("MODSTORE_CONTACT_WEB_SEARCH_BUDGET", raising=False)
    assert contact_web_search_budget_sec() == 5.0
    monkeypatch.setenv("MODSTORE_CONTACT_WEB_SEARCH_BUDGET", "3.5")
    assert contact_web_search_budget_sec() == 3.5
    monkeypatch.setenv("MODSTORE_CONTACT_WEB_SEARCH_BUDGET", "99")
    assert contact_web_search_budget_sec() == 20.0


@pytest.mark.asyncio
async def test_search_company_names_via_web_respects_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    import time

    from modstore_server import contact_company_web_search as ccw

    monkeypatch.setenv("MODSTORE_CONTACT_WEB_SEARCH_BUDGET", "1.2")
    monkeypatch.setattr(ccw, "contact_web_company_search_enabled", lambda: True)
    monkeypatch.setattr(
        ccw,
        "contact_company_web_search_queries",
        lambda q: [q, f"{q} site:qcc.com", f"{q} 企查查"],
    )

    calls = {"n": 0}

    async def _slow_fetch(*_a, **_k):  # type: ignore[no-untyped-def]
        calls["n"] += 1
        await asyncio.sleep(3.0)
        return [], "", ["slow"]

    monkeypatch.setattr(ccw, "_contact_company_web_fetch_one", _slow_fetch)

    started = time.monotonic()
    names, err, via = await ccw.search_company_names_via_web("成都修茈", max_results=5)
    elapsed = time.monotonic() - started
    assert names == []
    assert via == ""
    assert err and ("timeout" in err or "budget_exhausted" in err)
    assert elapsed < 2.5
    assert calls["n"] == 1
