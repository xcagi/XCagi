"""Lexical scoring shared by Persy and governed MemoryV2 retrieval."""

from __future__ import annotations

import re
from collections.abc import Iterator
from itertools import islice

_IDENTIFIER_WORD = re.compile(r"[a-z0-9]+(?:[._-][a-z0-9]+)*", re.ASCII | re.IGNORECASE)


def _identifier_words(text: str) -> Iterator[str]:
    # Never treat a truncated identifier as an entire work reference.
    # Two lookahead characters distinguish trailing punctuation from a continuation.
    for match in _IDENTIFIER_WORD.finditer(text, 0, 8002):
        if match.end() > 8000:
            break
        yield match.group().casefold()


def exact_identifiers(query: str) -> set[str]:
    """Work references, error codes and qualified config keys; skip ordinary prose."""
    qualified = (
        word
        for word in _identifier_words(query)
        if len(word) <= 64
        and any(c.isalpha() for c in word)
        and (any(c.isdigit() for c in word) or any(mark in word for mark in "._"))
    )
    return set(islice(qualified, 8))


def exact_identifier_hit(identifiers: set[str], statement: str) -> float:
    for term in _identifier_words(statement):
        if term in identifiers:
            return _lexical_score(term, {term}, statement[:8000])
    return 0.0


def _search_tokens(value: str) -> set[str]:
    text = str(value or "").casefold()
    tokens = set(re.findall(r"[a-z0-9][a-z0-9_.-]{1,30}", text))
    cjk = re.findall(r"[\u4e00-\u9fff]", text)
    tokens.update(cjk)
    tokens.update("".join(cjk[index : index + 2]) for index in range(len(cjk) - 1))
    return {token for token in tokens if token}


def _lexical_score(query: str, query_tokens: set[str], statement: str) -> float:
    normalized_query = re.sub(r"\s+", "", query).casefold()
    normalized_statement = re.sub(r"\s+", "", statement).casefold()
    if normalized_query and normalized_query in normalized_statement:
        return 1.0
    statement_tokens = _search_tokens(statement)
    if not query_tokens or not statement_tokens:
        return 0.0
    overlap = len(query_tokens & statement_tokens)
    if overlap == 0:
        return 0.0
    return min(
        1.0, overlap / max(1, len(query_tokens)) * 0.78 + overlap / len(statement_tokens) * 0.22
    )
