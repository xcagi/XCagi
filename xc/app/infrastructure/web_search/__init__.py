"""Pluggable web search for kitten analyzer and similar features."""

from typing import Any

from app.infrastructure.web_search.service import WebSearchHit, kitten_web_search

__all__ = ["kitten_web_search", "WebSearchHit", "search_context"]


async def search_context(context: dict[str, Any], message: str, user_key: str) -> dict[str, Any]:
    """Project only this turn's search, including an explicit failure receipt."""
    from app.utils.operational_errors import RECOVERABLE_ERRORS

    out = dict(context)
    for key in ("web_search_results", "web_search_meta", "web_search_error"):
        out.pop(key, None)
    if not out.get("kitten_web_search"):
        out.pop("kitten_search_domains", None)
        return out
    options = {}
    if "kitten_search_domains" in out:
        options["include_domains"] = out["kitten_search_domains"]
    try:
        result = await kitten_web_search(message.strip(), user_key=user_key, **options)
    except RECOVERABLE_ERRORS as exc:
        out["web_search_results"] = []
        out["web_search_error"] = "限定来源检索失败，未使用其他来源。" if options else str(exc)
        return out
    out["web_search_results"] = result.get("hits") if result.get("success") else []
    meta = {"provider": result.get("provider"), "query": result.get("query")}
    if "scope" in result:
        meta["scope"] = result["scope"]
        if result["scope"]["status"] == "no_match":
            out["web_search_error"] = "指定来源未返回符合条件的网页。"
    out["web_search_meta"] = meta
    if not result.get("success"):
        out["web_search_error"] = result.get("message") or "search failed"
    return out
