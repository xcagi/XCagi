"""Regression tests for request-scoped singleflight query embedding reuse (#2086)."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.application.dataset_rag.vector_index import QueryEmbeddingMemo, VectorIndexService


class _Embedder:
    def __init__(self, fn, identity=("model", "credential")):
        self.fn = fn
        self.identity = identity

    def query_reuse_identity(self):
        return self.identity

    def __call__(self, text):
        return self.fn(text)


def test_query_embedding_memo_deduplicates_concurrent_identical_queries():
    calls = []
    queried = []
    lock = threading.Lock()

    def fake_embedder(text):
        time.sleep(0.02)
        with lock:
            calls.append(text)
        return [float(len(text)), 1.0]

    class Backend:
        def query(self, dataset_id, vector, **kwargs):
            with lock:
                queried.append((dataset_id, list(vector), kwargs))
            return []

    service = VectorIndexService(backend=Backend(), embedder=_Embedder(fake_embedder))
    memo = QueryEmbeddingMemo()

    def worker(idx):
        with memo.activate():
            return service._query_vector_index_candidates(
                dataset_id=f"ds-{idx}",
                query="same query",
                top_k=50,
                tenant_id="tenant",
                version=1,
                metadata_filter={"dataset": f"ds-{idx}"},
            )

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(worker, range(16)))

    assert calls == ["same query"]
    assert results == [[] for _ in range(16)]
    assert {item[0] for item in queried} == {f"ds-{i}" for i in range(16)}
    assert len(queried) == 16
    assert all(item[2]["metadata_filter"] == {"dataset": item[0]} for item in queried)
    assert all(item[2]["tenant_id"] == "tenant" and item[2]["version"] == 1 for item in queried)
    assert all(item[1] == [10.0, 1.0] for item in queried)

    # Outside the activated scope, the original call remains uncached.
    service._query_vector_index_candidates(
        dataset_id="next", query="same query", top_k=50,
        tenant_id="tenant", version=1, metadata_filter={},
    )
    assert calls == ["same query", "same query"]


def test_query_embedding_memo_isolates_distinct_queries_and_fingerprints():
    calls = []

    def fake_embedder(text):
        calls.append(text)
        return [float(len(text)), 1.0]

    memo = QueryEmbeddingMemo()
    embedder = _Embedder(fake_embedder)
    assert memo.embed(embedder, query="q1", tenant_id="t1") == [2.0, 1.0]
    assert memo.embed(embedder, query="q1", tenant_id="t1") == [2.0, 1.0]
    assert memo.embed(embedder, query="q2", tenant_id="t1") == [2.0, 1.0]
    assert memo.embed(embedder, query="q1", tenant_id="t2") == [2.0, 1.0]
    embedder.identity = ("model-2", "credential")
    assert memo.embed(embedder, query="q1", tenant_id="t1") == [2.0, 1.0]
    embedder.identity = ("model-2", "credential-2")
    assert memo.embed(embedder, query="q1", tenant_id="t1") == [2.0, 1.0]
    assert QueryEmbeddingMemo().embed(embedder, query="q1", tenant_id="t1") == [2.0, 1.0]
    assert len(calls) == 6


def test_query_embedding_memo_does_not_cache_empty_or_failed_results():
    attempts = 0

    def flaky_embedder(text):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return []
        if attempts == 2:
            raise RuntimeError("synthetic failure")
        return [0.5, 0.5]

    memo = QueryEmbeddingMemo()
    embedder = _Embedder(flaky_embedder)
    assert memo.embed(embedder, query="q", tenant_id="t") == []
    with pytest.raises(RuntimeError):
        memo.embed(embedder, query="q", tenant_id="t")
    assert memo.embed(embedder, query="q", tenant_id="t") == [0.5, 0.5]
    assert memo.embed(embedder, query="q", tenant_id="t") == [0.5, 0.5]
    assert attempts == 3


def test_query_embedding_memo_unknown_identity_not_reused():
    calls = []

    def unknown(text):
        calls.append(text)
        return [1.0]

    memo = QueryEmbeddingMemo()
    assert memo.embed(unknown, query="q", tenant_id="t") == [1.0]
    assert memo.embed(unknown, query="q", tenant_id="t") == [1.0]
    assert calls == ["q", "q"]


def test_default_embedder_reuse_identity_tracks_remote_credential(monkeypatch):
    from app.infrastructure import llm
    from app.infrastructure.rag.rag_service import get_default_embedder

    class Service:
        mode = "remote"
        embedding_fingerprint = "model"

        def embed_query(self, text):
            return [1.0]

    monkeypatch.setattr(llm, "get_default_embedding_service", lambda: Service())
    monkeypatch.setenv("FHD_EMBEDDING_REMOTE_API_KEY", "synthetic-key-a")
    embedder = get_default_embedder()
    assert embedder is not None
    identity_a = embedder.query_reuse_identity()
    monkeypatch.setenv("FHD_EMBEDDING_REMOTE_API_KEY", "synthetic-key-b")
    identity_b = embedder.query_reuse_identity()
    assert identity_a[0] == identity_b[0] == "model"
    assert identity_a[1] != identity_b[1]
    assert embedder("q") == [1.0]
