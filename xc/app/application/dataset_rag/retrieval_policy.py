"""Pure tenant/version filters, lexical reranking, and fallback answers."""

from __future__ import annotations

import math
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

from app.application.dataset_rag.models import _clean_key
from app.domain.dataset_rag.metadata_condition import (
    CONDITION,
    compile_condition,
    legacy_metadata_matches,
)
from app.domain.dataset_rag.vector_similarity import embedding_fingerprint
from app.infrastructure.rag import RetrievedChunk
from app.utils.operational_errors import RECOVERABLE_ERRORS

_HIGHLIGHT_ASCII = re.compile(r"[A-Za-z0-9_]{2,}")
_HIGHLIGHT_CJK_RUN = re.compile(r"[\u4e00-\u9fff]{2,}")
_MAX_HIGHLIGHT_SPANS = 20


def highlight_spans(text: str, query: str) -> list[dict[str, int]]:
    """Locate query terms in ``text`` for UI highlighting.

    CJK is matched by bigrams (single characters are too noisy) and ASCII by
    whole words of two or more characters. Overlapping or adjacent spans are
    merged so the frontend can render one ``<mark>`` per phrase.
    """
    body = str(text or "")
    probe = str(query or "")
    if not body or not probe:
        return []
    terms = {match.group(0).lower() for match in _HIGHLIGHT_ASCII.finditer(probe)}
    for run in _HIGHLIGHT_CJK_RUN.findall(probe):
        terms.update(run[index : index + 2] for index in range(len(run) - 1))
    if not terms:
        return []
    lowered = body.lower()
    spans: list[tuple[int, int]] = []
    for term in terms:
        start = lowered.find(term)
        while start >= 0:
            spans.append((start, start + len(term)))
            start = lowered.find(term, start + 1)
    if not spans:
        return []
    spans.sort()
    merged: list[tuple[int, int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return [{"start": start, "end": end} for start, end in merged[:_MAX_HIGHLIGHT_SPANS]]


def _filter_chunks(
    chunks: list[RetrievedChunk],
    *,
    tenant_id: str,
    version: str | int,
    metadata_filter: dict[str, Any],
) -> list[RetrievedChunk]:
    selected = list(chunks)
    tenant_key = _clean_key(str(tenant_id or ""), default="") if tenant_id else ""
    if tenant_key:
        selected = [
            chunk
            for chunk in selected
            if str((chunk.metadata or {}).get("tenant_id") or "") == tenant_key
        ]
    if metadata_filter:
        condition = compile_condition(metadata_filter)
        if condition is not None:
            selected = [chunk for chunk in selected if condition(chunk.metadata or {})]
            metadata_filter = {
                key: value for key, value in metadata_filter.items() if key != CONDITION
            }
        if metadata_filter:
            selected = [chunk for chunk in selected if _metadata_matches(chunk, metadata_filter)]
    version_text = str(version or "").strip()
    if not version_text:
        return selected
    if version_text.lower() == "latest":
        latest_by_scope: dict[tuple[str, str], int] = {}
        for chunk in selected:
            metadata = chunk.metadata or {}
            scope = (
                str(metadata.get("tenant_id") or ""),
                str(metadata.get("source") or chunk.source or ""),
            )
            latest_by_scope[scope] = max(
                latest_by_scope.get(scope, 0), int(metadata.get("document_version") or 1)
            )
        return [
            chunk
            for chunk in selected
            if int((chunk.metadata or {}).get("document_version") or 1)
            == latest_by_scope.get(
                (
                    str((chunk.metadata or {}).get("tenant_id") or ""),
                    str((chunk.metadata or {}).get("source") or chunk.source or ""),
                ),
                1,
            )
        ]
    normalized = version_text[1:] if version_text.lower().startswith("v") else version_text
    return [
        chunk
        for chunk in selected
        if str((chunk.metadata or {}).get("document_version") or "") == normalized
        or str((chunk.metadata or {}).get("version_label") or "") == version_text
    ]


def _metadata_matches(chunk: RetrievedChunk, metadata_filter: dict[str, Any]) -> bool:
    metadata = dict(chunk.metadata or {})
    metadata.setdefault("source", chunk.source)
    return legacy_metadata_matches(metadata, metadata_filter)


def _rerank_chunks(query: str, chunks: list[RetrievedChunk], *, top_k: int) -> list[RetrievedChunk]:
    query_terms = set(_tokenize_for_rerank(query))
    if not query_terms:
        return chunks[:top_k]
    reranked: list[RetrievedChunk] = []
    for chunk in chunks:
        chunk_terms = set(_tokenize_for_rerank(chunk.text))
        overlap = len(query_terms & chunk_terms)
        exact_bonus = (
            1.0 if query.strip().lower() and query.strip().lower() in chunk.text.lower() else 0.0
        )
        boost = overlap / max(1, len(query_terms)) + exact_bonus
        reranked.append(
            RetrievedChunk(
                text=chunk.text,
                score=float(chunk.score) + boost,
                source=f"{chunk.source}+rerank" if "rerank" not in chunk.source else chunk.source,
                chunk_index=chunk.chunk_index,
                char_start=chunk.char_start,
                char_end=chunk.char_end,
                metadata=chunk.metadata,
                source_url=chunk.source_url,
                page=chunk.page,
            )
        )
    return sorted(reranked, key=lambda item: item.score, reverse=True)[:top_k]


def valid_rerank_score(value: Any) -> bool:
    return type(value) in (int, float) and 0 <= value <= 1


def rerank_failure(*, invalid: bool = False, **scope: Any) -> dict[str, Any]:
    return {
        **scope,
        "success": False,
        "error_code": "invalid_rerank_threshold" if invalid else "rerank_unavailable",
        "message": (
            "rerank_score_threshold 必须是 0 至 1 的数值"
            if invalid
            else "逐片精排不可用，请检查模型、分数尺度及打分结果"
        ),
        "chunks": [],
        "answer": "",
        "citations": [],
        "answer_grounded": False,
    }


@dataclass
class RerankFloor:
    """One final ranking pass. Report a contract only after validating the entire batch."""

    threshold: float
    report: dict[str, Any] = field(default_factory=dict, init=False)


def _semantic_rerank_chunks(
    query: str,
    chunks: list[RetrievedChunk],
    *,
    top_k: int,
    auto: bool = False,
    floor: RerankFloor | None = None,
) -> list[RetrievedChunk] | None:
    """None means unavailable. An empty filtered list must never trigger lexical fallback."""
    if not chunks:
        return [] if floor is not None else None
    try:
        from app.infrastructure.rag.reranker import get_default_reranker

        reranker = get_default_reranker(auto=True) if auto else get_default_reranker()
        if reranker is None or not callable(getattr(reranker, "score", None)):
            return None
        scores = reranker.score(query, [chunk.text for chunk in chunks])
        contract = getattr(reranker, "unit_score_contract", None) if floor else None
    except (RuntimeError, TypeError, OverflowError):
        if floor is not None:
            return None
        raise
    except RECOVERABLE_ERRORS:
        return None
    if not isinstance(scores, (list, tuple)) or len(scores) != len(chunks):
        return None
    # Ordinary cross-encoder logits need not be in [0, 1], but every score
    # must be a finite number before sorting or exposing it in a response.
    try:
        if not all(type(score) in (int, float) and math.isfinite(score) for score in scores):
            return None
    except OverflowError:
        return None
    if floor is not None:
        if (
            not isinstance(contract, dict)
            or contract.get("scale") != "unit_interval"
            or not contract.get("backend")
            or not contract.get("model_sha256")
            or not all(valid_rerank_score(score) for score in scores)
        ):
            return None
        floor.report["rerank_filter"] = {
            **contract,
            "threshold": floor.threshold,
            "mode": "text_cross_encoder",
            "evidence_scope": "anchors_only",
        }
    reranked = [
        replace(
            chunk,
            score=float(score),
            source=chunk.source if "rerank" in chunk.source else f"{chunk.source}+rerank",
        )
        for chunk, score in zip(chunks, scores, strict=True)
        if floor is None or score >= floor.threshold
    ]
    return sorted(reranked, key=lambda item: item.score, reverse=True)[:top_k]


def _tokenize_for_rerank(text: str) -> list[str]:
    cleaned = "".join(ch.lower() if ch.isalnum() else " " for ch in text)
    return [part for part in cleaned.split() if part]


# 问题里常见的疑问/虚词二元组，出现在任何文档里都不代表「命中证据」。
_QUERY_TERM_STOPWORDS = frozenset(
    {
        "怎么",
        "什么",
        "如何",
        "可以",
        "需要",
        "多少",
        "哪些",
        "是否",
        "一下",
        "我们",
        "你们",
        "这个",
        "那个",
        "还是",
        "或者",
        "以及",
        "请问",
        "帮我",
        "推荐",
    }
)
_DEFAULT_MIN_RELEVANCE = 0.1


def _query_terms(text: str) -> set[str]:
    """中文按二元组、英文数字按词的查询词集合（去掉疑问/虚词）。"""
    terms: set[str] = set()
    for part in re.findall(r"[\u4e00-\u9fff]+|[a-z0-9]+", str(text or "").lower()):
        if re.match(r"[\u4e00-\u9fff]", part):
            if len(part) == 1:
                continue
            terms.update(part[index : index + 2] for index in range(len(part) - 1))
        else:
            terms.add(part)
    return terms - _QUERY_TERM_STOPWORDS


def _query_coverage(query: str, text: str) -> float:
    """查询词在候选文本中的覆盖率；无可用查询词时按 1.0 处理。"""
    query_terms = _query_terms(query)
    if not query_terms:
        return 1.0
    return len(query_terms & _query_terms(text)) / len(query_terms)


def _vector_similarity(left: list[float], right: list[float]) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    left_norm = math.sqrt(sum(value * value for value in left))
    right_norm = math.sqrt(sum(value * value for value in right))
    if not left_norm or not right_norm:
        return 0.0
    return dot / (left_norm * right_norm)


def mmr_rerank(
    query: str,
    chunks: list[RetrievedChunk],
    *,
    lambda_: float,
    top_k: int,
    embedder: Callable[[str], list[float]] | None = None,
) -> list[RetrievedChunk]:
    """Maximal Marginal Relevance：在相关性与结果多样性之间折中。

    成熟的 RAG 框架用 MMR 避免同一段内容的不同切片占满 top-k。有向量时用余弦
    相似度，没有时回退到查询词覆盖率，保证 hash 降级模式同样可用。
    """
    if len(chunks) <= 1 or lambda_ <= 0:
        return chunks[:top_k]
    lambda_ = max(0.0, min(float(lambda_), 1.0))
    vectors: list[list[float]] = []
    fingerprint = embedding_fingerprint(embedder)
    if embedder is not None:
        for chunk in chunks:
            cached = (chunk.metadata or {}).get("_embedding")
            if isinstance(cached, list) and cached:
                if (
                    fingerprint
                    and (chunk.metadata or {}).get("_embedding_fingerprint") != fingerprint
                ):
                    vectors = []
                    break
                vectors.append([float(value) for value in cached])
                continue
            try:
                vectors.append(list(embedder(chunk.text)))
            except RECOVERABLE_ERRORS:
                vectors = []
                break
    if vectors and len(vectors) != len(chunks):
        vectors = []
    relevance = [_query_coverage(query, chunk.text) for chunk in chunks]
    if not any(relevance):
        relevance = [float(chunk.score) for chunk in chunks]
        ceiling = max(relevance) or 1.0
        relevance = [value / ceiling for value in relevance]
    selected: list[int] = []
    remaining = list(range(len(chunks)))
    while remaining and len(selected) < max(1, min(int(top_k), len(chunks))):
        best_index = remaining[0]
        best_value = float("-inf")
        for index in remaining:
            if vectors:
                similarity = max(
                    (_vector_similarity(vectors[index], vectors[picked]) for picked in selected),
                    default=0.0,
                )
            else:
                terms = _query_terms(chunks[index].text)
                similarity = max(
                    (
                        len(terms & _query_terms(chunks[picked].text))
                        / max(1, len(terms | _query_terms(chunks[picked].text)))
                        for picked in selected
                    ),
                    default=0.0,
                )
            value = lambda_ * relevance[index] - (1.0 - lambda_) * similarity
            if value > best_value:
                best_value, best_index = value, index
        selected.append(best_index)
        remaining.remove(best_index)
    return [chunks[index] for index in selected]


def _chunk_coverage(query: str, chunk: RetrievedChunk) -> float:
    best = _query_coverage(query, chunk.text)
    questions = (chunk.metadata or {}).get("auto_questions")
    if isinstance(questions, (list, tuple)):
        for question in questions[:8]:
            text = str(question or "").strip()
            if not text:
                continue
            coverage = _query_coverage(query, text)
            # 生成问题常带通用疑问词，低覆盖率（如 0.25）不足以证明相关。
            if coverage >= 0.5:
                best = max(best, coverage)
    return best


def evidence_grounding(query: str, chunks: list[RetrievedChunk]) -> float:
    """取前若干候选里最高的查询覆盖率，作为「有证据」的保守判据。

    自动生成的问题命中同样算证据（Q&A 索引增强），否则问题式提问会被误拒。
    """
    candidates = chunks[:5]
    return max((_chunk_coverage(query, chunk) for chunk in candidates), default=0.0)


def default_min_relevance() -> float:
    raw = os.environ.get("XCAGI_KB_MIN_RELEVANCE", "").strip()
    try:
        value = float(raw)
    except ValueError:
        return _DEFAULT_MIN_RELEVANCE
    return max(0.0, min(value, 1.0))


def resolve_min_relevance(requested: float | None) -> float:
    if requested is None or requested <= 0:
        return default_min_relevance()
    return max(0.0, min(float(requested), 1.0))


def resolve_mmr_lambda(requested: float | None) -> float:
    """MMR 强度：0 表示关闭；环境 ``XCAGI_KB_MMR_LAMBDA`` 可设默认。"""
    try:
        if requested is not None and float(requested) > 0:
            return max(0.0, min(float(requested), 1.0))
    except (TypeError, ValueError):
        pass
    raw = os.environ.get("XCAGI_KB_MMR_LAMBDA", "").strip()
    try:
        value = float(raw)
    except ValueError:
        return 0.0
    return max(0.0, min(value, 1.0))


def _deterministic_answer(query: str, chunks: list[RetrievedChunk]) -> str:
    """Customer-facing fallback when no LLM is wired (知识库 / 智能对话 tone)."""
    if not chunks:
        return ""
    excerpt = chunks[0].text.strip().replace("\n", " ")
    if len(excerpt) > 320:
        excerpt = excerpt[:317].rstrip() + "..."
    # Align with Chinese product UX (智能对话 / Persy 知识库); keep [1] citation marker.
    q = str(query or "").strip()
    prefix = f"根据知识库资料，关于「{q}」：" if q else "根据知识库资料："
    return f"{prefix}{excerpt} [1]"
