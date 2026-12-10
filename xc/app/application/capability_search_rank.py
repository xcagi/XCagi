"""Shared lightweight multilingual capability ranking; never an authority check."""

from __future__ import annotations

import re
import unicodedata

_WORDS = re.compile(r"[a-z0-9_]+|[\u3400-\u9fff]+")
_ALIASES = (
    ("商品数量", "商品总数"),
    ("商品个数", "商品总数"),
    ("商品总量", "商品总数"),
    ("市场有多少商品", "市场 商品总数"),
    ("市场有几个商品", "市场 商品总数"),
    ("商品有多少", "商品总数"),
    ("商品有几个", "商品总数"),
    ("交付情况", "交付统计"),
    ("客户交付进度", "客户交付"),
    ("销售单", "销售订单"),
    ("采购单", "采购订单"),
    ("存货", "库存"),
    ("考勤打卡", "考勤"),
    ("工资条", "薪资"),
    ("对账单", "对账"),
    ("售后工单", "售后服务"),
)
_GENERIC = frozenset({"查询", "统计", "查看", "请问", "一下", "多少", "帮我", "数量", "总数"})
# Strip conversational wrappers before splitting into Chinese bigrams; otherwise
# boundary grams such as “查市” and “问客” overwhelm the actual domain words.
_QUERY_WRAPPERS = re.compile(r"请问|麻烦|帮我|给我|查一下|看一下|查询一下|查看一下|有多少|有几个|有几家|是多少")


def _normalize(value: str) -> str:
    text = unicodedata.normalize("NFKC", value).casefold()
    for source, target in _ALIASES:
        text = text.replace(source, target)
    return text.strip()


def _terms(value: str) -> set[str]:
    terms: set[str] = set()
    for word in _WORDS.findall(value):
        if word.isascii() or len(word) == 1:
            terms.add(word)
        else:
            terms.update(word[i:i + 2] for i in range(len(word) - 1))
    return terms - _GENERIC or terms


def capability_search_score(
    query: str, identity: str, description: str, *, domain: str = ""
) -> int:
    """Exact identity/phrase first, then normalized lexical coverage.

    No embedding/model call, no authorization caching, no popularity override.
    A nonpositive result is not a candidate for a nonempty query.
    """
    query = _normalize(query)[:200]
    identity = _normalize(identity)
    text = f"{identity} {_normalize(description)} {_normalize(domain)}"
    if not query:
        return 0
    if query == identity:
        return 1000
    if query in text:
        return 100 + len(query)
    content = _QUERY_WRAPPERS.sub(" ", query)
    terms = _terms(content) or _terms(query)
    matches = {term for term in terms if term in text}
    if not matches:
        return 0
    return 10 * len(matches) + sum(len(term) for term in matches)


def capability_contract(spec) -> dict:
    """Serialize the already-authorized action, identically for search and describe."""
    return {
        "tool_id": spec.tool_id,
        "action": spec.action,
        "description": spec.description,
        "input_schema": spec.input_schema,
        "output_schema": spec.output_schema,
        "schema_digest": spec.schema_digest,
        "read_only": spec.read_only,
        "read_only_if_unset": spec.read_only_if_unset,
        "risk": spec.risk,
        "idempotent": spec.idempotent,
        "required_params": spec.required_params,
        "timeout_seconds": spec.timeout_seconds,
        "approval_required": spec.approval_required,
    }
