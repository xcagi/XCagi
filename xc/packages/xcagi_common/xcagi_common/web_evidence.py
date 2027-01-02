"""Shared lexical evidence admission; retrieval is not a business conclusion."""

from __future__ import annotations

import re
import unicodedata
from urllib.parse import urlsplit

SITE_FILTER = re.compile(r"(?i)(?<!\S)site:(\S+)")
_WORD = re.compile(r"[^\W\u3400-\u9fff]+(?:\+\+|#)?|[\u3400-\u9fff]+")


# The service emits only these public outcomes. The host and ledger share their meaning.
_PROVIDERS = {
    "provider_timeout": ("timeout", "搜索提供者未在时限内返回"),
    "provider_unavailable": ("unavailable", "搜索提供者不可用"),
    "provider_invalid_response": ("invalid_response", "搜索提供者返回异常"),
    "provider_unknown_response": ("unknown_response", "搜索提供者结果状态无法核实"),
    "provider_rejected": ("refused", "搜索提供者拒绝请求"),
    "provider_rate_limited": ("rate_limited", "搜索提供者明确限制请求频率"),
    "provider_mixed_outcomes": ("mixed", "多个搜索尝试返回不同状态"),
    "no_candidates": ("insufficient_evidence", "搜索提供者未返回网页候选"),
}
PROVIDER_REASONS = {code: reason for code, (reason, _) in _PROVIDERS.items()}
SEARCH_MESSAGES = {
    **{code: message for code, (_, message) in _PROVIDERS.items()},
    "search_timeout": "公开检索超过时限",
    "no_matching_sources": "网页候选未通过相关性或来源范围核验",
    "no_attributable_passage": "候选正文或摘要不能支持查询",
    "evidence_budget_exhausted": "未能在摘录预算内保留证据",
    "no_evidence": "未查到可核实的网页，无法确认最新信息",
}


def within_site(host: str, query: str) -> bool:
    host = host.lower().rstrip(".")
    domains = [d.lower().rstrip(".") for d in SITE_FILTER.findall(query)]
    return not domains or any(host == d or host.endswith("." + d) for d in domains)


def terms(text: str) -> list[str]:
    words = []
    for part in _WORD.findall(unicodedata.normalize("NFKC", text).casefold()):
        if not ("\u3400" <= part[0] <= "\u9fff") or len(part) < 2:
            words.append(part)
        else:
            words.extend(part[i : i + 2] for i in range(len(part) - 1))
    return words


_SYMBOL = re.compile(r"\b([A-Z][a-zA-Z0-9_]+)\.([a-z]\w*)\b")


def passage_matches(query: str, excerpt: str, *, title: str = "", url: str = "") -> bool:
    """Require actual passage overlap; source attribution only supplements short topics."""
    topic = unicodedata.normalize("NFKC", SITE_FILTER.sub("", query))
    seen = set(terms(excerpt[:1000]))
    try:
        origin = urlsplit(url)
        attribution = set(terms(title[:180] + " " + (origin.hostname or "") + " " + origin.path))
    except ValueError:
        return False
    # An overview or an unrelated use of the same member name is not named-method evidence.
    named = _SYMBOL.findall(topic)
    members = _SYMBOL.findall(excerpt[:1000])
    wanted = set(terms(topic))
    if named:
        identities = {part.casefold() for pair in named for part in pair}
        context = wanted - identities
        if any((owner, member) not in members and any(m == member for _, m in members)
               for owner, member in named):
            return False
        return (all(member.casefold() in seen and owner.casefold() in seen | attribution
                    for owner, member in named)
                and (not context or bool(context & (seen | attribution))))
    # Short API topics can use a fully qualified member as a body anchor.
    # Require both a queried document name and a matching owner in the excerpt.
    if 0 < len(wanted) <= 2 and wanted <= attribution and not wanted & seen:
        document = origin.path.rsplit("/", 1)[-1].split(".", 1)[0].casefold()
        return document in wanted and any(
            len(owner) >= 4 and document.startswith(owner.casefold())
            for owner, _ in members
        )
    matched = wanted & seen
    groups = [set(group) for part in topic.split() if (group := terms(part))]
    if len(wanted) == 2:
        # A short topic may name its publisher or documented entity in the source;
        # it still needs actual evidence, not merely a matching title or URL.
        return bool(matched) and wanted <= seen | attribution
    minimum = min(len(wanted), max(3 if len(wanted) >= 4 else 2, (len(wanted) + 1) // 2))
    return (bool(wanted) and len(matched) >= minimum
            and (len(groups) < 2 or sum(bool(group & seen) for group in groups) >= 2))
