"""Public search candidates, lexical ranking, and attributable passages."""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urldefrag, urljoin, urlsplit

from async_lru import alru_cache

from xcagi_common.web_evidence import SITE_FILTER, passage_matches, terms, within_site

from .operational_errors import RECOVERABLE_ERRORS
from .search_provider_status import PROVIDER_CODES, ProviderRows, combined_status, failure_codes, public_code
from .web_page_fetch import is_fetchable_http_url

Row = dict[str, Any]


def variants(query: str) -> list[str]:
    """Keep originals, quoted phrases and site filters. Never add private context."""
    parts = SITE_FILTER.sub("", query).split()
    if len(parts) < 2 or '"' in query:
        return [query]
    # Rotate distinctive identifiers and quote long unsegmented phrases.
    suffix = " ".join(m.group() for m in SITE_FILTER.finditer(query))
    focus = next((x for x in parts if x.isascii() and x.isupper() and len(x) >= 2), parts[1])
    phrase = max(parts, key=len)
    alternatives = [query, " ".join([focus, *[x for x in parts if x != focus], suffix]).strip()]
    if any("." in part for part in parts) and focus.isascii():
        alternatives.append(f"{focus} {suffix}".strip())
    elif len(phrase) >= 5 and not phrase.isascii():
        alternatives.append(f'"{phrase}" {suffix}'.strip())
    else:
        if len(parts) > 3:
            # Preserve distinctive first/last terms instead of letting the
            # provider discard them in favour of generic middle words.
            alternatives.append(" ".join([f'"{parts[0]}"', *parts[1:-1], f'"{parts[-1]}"', suffix]).strip())
    return list(dict.fromkeys(alternatives))


def ranked(query: str, candidates: list[Row], limit: int) -> list[Row]:
    tokens = set(terms(SITE_FILTER.sub("", query)))
    if not tokens:
        return []
    rows: dict[str, Row] = {}
    corpus = []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        url = candidate.get("url")
        if not isinstance(url, str) or len(url) > 1500 or any(ch.isspace() for ch in url):
            continue
        try:
            clean = urldefrag(url)[0]
            host = (urlsplit(clean).hostname or "").lower().rstrip(".")
        except ValueError:
            continue
        if clean in rows or not is_fetchable_http_url(clean):
            continue
        if not within_site(host, query):
            continue
        title = str(candidate.get("title") or "")[:220]
        snippet = str(candidate.get("content") or "")[:1500]
        doc = terms(
            title
            + " "
            + title
            + " "
            + snippet
            + " "
            + url
            + " "
            + str(candidate.get("page_content") or "")[:900]
        )
        # A broad brand hit by itself cannot support a multi-term query.
        if len(tokens) > 1 and len(tokens.intersection(doc)) < (3 if len(tokens) > 9 else 2):
            continue
        rows[clean] = dict(candidate, title=title or url, content=snippet, url=url)
        corpus.append(doc)
    if not rows:
        return []
    from .hybrid_retriever import _load_bm25s

    index = _load_bm25s().BM25(method="lucene")
    index.index(corpus, show_progress=False)
    scores = index.get_scores(sorted(tokens))

    # Prefer exact title/path hits over a tangential match in long boilerplate.
    def relevance(pair):
        score, row = pair
        key_terms = set(terms(row["title"] + " " + urlsplit(row["url"]).path))
        # A matching publisher and method identifier are strong signals for API references.
        publisher = tokens.intersection(terms(urlsplit(row["url"]).hostname or ""))
        passage = set(terms(str(row.get("page_content") or "")[:900]))
        identifiers = {
            name.split(".")[-1]
            for name in re.findall(r"\b\w+(?:\.\w+)+", SITE_FILTER.sub("", query.casefold()))
        }
        return (
            float(score)
            + 2 * len(tokens & key_terms)
            + 3 * len(publisher)
            + 5 * len(identifiers & passage)
        )

    return [
        row for _, row in sorted(zip(scores, rows.values()), key=relevance, reverse=True)[:limit]
    ]


async def _site_links(query: str, rows: list[Row], limit: int) -> list[Row]:
    """Follow at most one on-site index for an explicit site: constraint."""
    from .web_page_fetch import fetch_page_text, web_fetch_pages_enabled

    if not web_fetch_pages_enabled():
        return []
    for row in rows:
        url = row.get("url", "")
        if not isinstance(url, str) or not is_fetchable_http_url(url):
            continue
        if not within_site(urlsplit(url).hostname or "", query):
            continue
        links: list[dict[str, str]] = []
        await fetch_page_text(url, query=query, timeout=2.5, local_links=links)
        candidates = [
            {
                "url": urljoin(url, item["path"]),
                "title": item["title"],
                "crawl_engine": row["crawl_engine"],
            }
            for item in links
        ]
        return await asyncio.to_thread(ranked, query, candidates, min(3, limit))
    return []


async def retrieve(query: str, limit: int, *, require_passages: bool = False) -> tuple[ProviderRows, str, str | None]:
    from . import research_tools as rt

    outcomes: set[str] = set()

    async def collect(engine: str, q: str) -> list[Row]:
        error = None
        try:
            async with asyncio.timeout(4):
                if engine == "bing":
                    rows, name, error = await rt.web_search_crawl_parallel(q, max_results=limit)
                elif engine == "searxng":
                    rows, name = await rt.searxng_search(q, max_results=limit), engine
                elif engine == "tavily":
                    rows, name = await rt.tavily_search(q, max_results=limit), engine
                else:
                    rows, error, name = await rt._web_search_free_tier(q, limit)
                if not isinstance(rows, list):
                    outcomes.add("provider_invalid_response")
                    return []
                valid = [dict(row, crawl_engine=name) for row in rows
                         if isinstance(row, dict) and isinstance(row.get("url"), str) and row["url"].strip()
                         and all(row.get(field) is None or isinstance(row[field], str)
                                 for field in ("title", "content", "page_content"))]
                outcomes.update(public_code(value) for value in getattr(rows, "observed", ()))
                if error:
                    outcomes.update(public_code(value) for value in (error if isinstance(error, list) else [error]))
                if valid:
                    outcomes.add("candidates")
                if len(valid) < len(rows):
                    outcomes.add("provider_invalid_response")
                elif not rows and not error:
                    outcomes.add("no_candidates")
                return valid
        except RECOVERABLE_ERRORS as exc:
            outcomes.update(failure_codes(exc))
        return []

    async def check_candidates(rows: list[Row]) -> list[Row]:
        selected = await asyncio.to_thread(ranked, query, rows, limit)
        if not selected or not require_passages:
            return selected
        enriched = await rt._web_results_for_llm(selected, max_results=limit, query=query)
        verified = [row for row in await asyncio.to_thread(ranked, query, enriched, limit)
                    if passage_matches(query, str(row.get("page_content") or row.get("content") or ""),
                                       title=row["title"], url=row["url"])]
        if not verified:
            outcomes.add("no_attributable_passage")
        return verified

    primary = "searxng" if rt.searxng_instance_url() else "bing"
    batches = await asyncio.gather(*(collect(primary, q) for q in variants(query)))
    raw = [item for batch in batches for item in batch]
    selected = await check_candidates(raw)
    restricted = {"provider_rejected", "provider_rate_limited"}
    if not selected and not restricted.intersection(outcomes) and SITE_FILTER.search(query):
        selected = await check_candidates(await _site_links(query, raw, limit))
    if not selected:
        # Only the configured aggregator decides which providers may receive a query.
        backups = [] if primary == "searxng" else ["tavily", "free"] if rt.tavily_api_key() else ["free"]
        for engine in backups:
            if restricted.intersection(outcomes):
                break
            other = await collect(engine, query)
            selected = await check_candidates(other)
            if selected:
                break
    via = "+".join(dict.fromkeys(str(row["crawl_engine"]) for row in selected))
    reason = ("no_attributable_passage" if "no_attributable_passage" in outcomes
              else "no_matching_sources" if "candidates" in outcomes else combined_status(outcomes))
    return ProviderRows(selected, sorted(outcomes)), via, None if selected else reason


class NoEvidence(Exception):
    """Only host-owned, non-sensitive diagnostics leave the retrieval layer."""

    def __init__(self, reason: str, observed=()):
        self.observed = tuple(sorted(set(observed) & PROVIDER_CODES))
        super().__init__(reason)


async def uncached_evidence(scope: str, query: str, limit: int) -> tuple[list[Row], str, str]:
    rows, via, reason = await retrieve(query, limit, require_passages=True)
    if not rows:
        raise NoEvidence(reason or "no_candidates", rows.observed)
    return rows, via, datetime.now(timezone.utc).isoformat(timespec="seconds")


evidence = alru_cache(maxsize=128, ttl=45)(uncached_evidence)


def project(rows: list[Row], via: str, at: str, cap: int, *, query: str = "") -> Row:
    """Only list URLs whose excerpts made it into the finite evidence budget."""
    blocks: list[str] = []
    sources: list[Row] = []
    for item in rows:
        passage = str(item.get("page_content") or item.get("content") or "").strip()
        if not passage:
            continue
        number = len(sources) + 1
        header = f"[{number}] {item['title']}\nURL: {item['url']}\n"
        remaining = cap - sum(map(len, blocks)) - len(header) - 2
        if remaining < 64:
            break
        excerpt = passage[: min(1400, remaining)]
        if query and not passage_matches(query, excerpt, title=item["title"], url=item["url"]):
            continue
        blocks.append(header + excerpt + "\n\n")
        sources.append(
            dict(
                id=number,
                title=item["title"],
                url=item["url"],
                kind="web",
                engine=item.get("engine") or item.get("crawl_engine") or via,
                published=str(item.get("publishedDate") or "")[:60],
                fetched_at=at,
                excerpt=excerpt,
                evidence="page" if item.get("page_content") else "snippet",
            )
        )
    if not sources:
        raise NoEvidence("evidence_budget_exhausted", getattr(rows, "observed", ()))
    return dict(
        ok=True,
        query=query,
        via=via,
        context_pack="".join(blocks).strip(),
        sources=sources,
        warnings=[],
        web_error=None,
        error=None,
        provider_outcomes=list(getattr(rows, "observed", ())),
        pages_fetched=sum(s["evidence"] == "page" for s in sources),
    )
