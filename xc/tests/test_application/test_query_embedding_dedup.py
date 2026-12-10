"""Regression tests for per-turn query embedding deduplication (#2086)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import threading
import time

from app.application.dataset_rag.vector_index import (
    QueryEmbeddingScope,
    VectorIndexService,
    query_embedding_scope,
)
from app.infrastructure.rag import RetrievedChunk


class _FakeBackend:
    def __init__(self) -> None:
        self.queries: list[tuple[str, list[float]]] = []
        self._lock = threading.Lock()

    def query(
        self,
        dataset_id: str,
        vector: list[float],
        *,
        top_k: int,
        tenant_id: str,
        version: str | int,
        metadata_filter: dict,
    ) -> list[RetrievedChunk]:
        with self._lock:
            self.queries.append((dataset_id, list(vector)))
        return [
            RetrievedChunk(
                text=f"hit-{dataset_id}",
                score=0.9,
                source="vector",
                chunk_index=0,
                char_start=0,
                char_end=10,
                metadata=dict(metadata_filter),
            )
        ]


def test_query_embedding_scope_deduplicates_16_concurrent_datasets() -> None:
    calls: list[str] = []
    call_lock = threading.Lock()

    def embedder(text: str) -> list[float]:
        time.sleep(0.02)
        with call_lock:
            calls.append(text)
        return [float(len(text)), 1.0]

    backend = _FakeBackend()
    svc = VectorIndexService(backend=backend, embedder=embedder)
    scope = QueryEmbeddingScope()

    def run_one(idx: int) -> list[RetrievedChunk] | None:
        with query_embedding_scope(scope):
            return svc._query_vector_index_candidates(
                dataset_id=f"ds-{idx}",
                query="退款政策是什么",
                top_k=4,
                tenant_id="t1",
                version=1,
                metadata_filter={},
            )

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(run_one, range(16)))

    assert len(calls) == 1
    assert len(backend.queries) == 16
    assert all(res and len(res) == 1 for res in results)


def test_query_embedding_scope_separates_distinct_queries_and_does_not_cache_empty() -> None:
    calls: list[str] = []
    fail_once = {"flag": True}

    def embedder(text: str) -> list[float]:
        calls.append(text)
        if text == "flaky" and fail_once["flag"]:
            fail_once["flag"] = False
            return []
        return [1.0, 2.0]

    scope = QueryEmbeddingScope()
    assert scope.get_or_compute("fp1", "q1", lambda: embedder("q1")) == [1.0, 2.0]
    assert scope.get_or_compute("fp1", "q1", lambda: embedder("q1")) == [1.0, 2.0]
    assert scope.get_or_compute("fp1", "q2", lambda: embedder("q2")) == [1.0, 2.0]
    assert scope.get_or_compute("fp2", "q1", lambda: embedder("q1")) == [1.0, 2.0]
    # Empty vector is not cached; next call succeeds.
    assert scope.get_or_compute("fp1", "flaky", lambda: embedder("flaky")) == []
    assert scope.get_or_compute("fp1", "flaky", lambda: embedder("flaky")) == [1.0, 2.0]
    assert calls == ["q1", "q2", "q1", "flaky", "flaky"]
