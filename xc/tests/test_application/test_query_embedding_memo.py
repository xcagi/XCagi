"""Regression tests for request-scoped singleflight query embedding reuse (#2086)."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

from app.application.dataset_rag.vector_index import (
    QueryEmbeddingMemo,
    use_query_embedding_memo,
)


def test_query_embedding_memo_deduplicates_concurrent_identical_queries():
    calls = 0
    calls_lock = threading.Lock()

    def fake_embedder(text: str) -> list[float]:
        nonlocal calls
        time.sleep(0.02)
        with calls_lock:
            calls += 1
        return [float(len(text)), 1.0]

    memo = QueryEmbeddingMemo()

    def worker(dataset_idx: int) -> list[float] | None:
        with use_query_embedding_memo(memo):
            return memo.get_or_compute(fake_embedder, "fp-model-a", "same query")

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(worker, range(16)))

    assert calls == 1
    assert all(res == [10.0, 1.0] for res in results)


def test_query_embedding_memo_isolates_distinct_queries_and_fingerprints():
    calls: list[tuple[str, str]] = []

    def make_embedder(tag: str):
        def _embed(text: str) -> list[float]:
            calls.append((tag, text))
            return [1.0, float(len(text))]

        return _embed

    memo = QueryEmbeddingMemo()
    emb_a = make_embedder("a")
    emb_b = make_embedder("b")

    assert memo.get_or_compute(emb_a, "fp-a", "q1") == [1.0, 2.0]
    assert memo.get_or_compute(emb_a, "fp-a", "q1") == [1.0, 2.0]
    assert memo.get_or_compute(emb_a, "fp-a", "q2") == [1.0, 2.0]
    assert memo.get_or_compute(emb_b, "fp-b", "q1") == [1.0, 2.0]
    assert len(calls) == 3


def test_query_embedding_memo_does_not_cache_empty_or_failed_results():
    attempts = 0

    def flaky_embedder(text: str) -> list[float]:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return []
        return [0.5, 0.5]

    memo = QueryEmbeddingMemo()
    assert memo.get_or_compute(flaky_embedder, "fp-a", "q") == []
    assert memo.get_or_compute(flaky_embedder, "fp-a", "q") == [0.5, 0.5]
    assert memo.get_or_compute(flaky_embedder, "fp-a", "q") == [0.5, 0.5]
    assert attempts == 2
