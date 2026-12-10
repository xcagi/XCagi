"""hash 降级 embedding：二元组哈希、维度迁移与相似度。"""

from __future__ import annotations

from unittest.mock import Mock

import pytest

from app.application.dataset_rag.models import _DatasetState
from app.application.dataset_rag.vector_index import VectorIndexService, backfill_missing_embeddings
from app.infrastructure.llm.embedding_service import EmbeddingService
from app.infrastructure.rag import RetrievedChunk


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def test_hash_embedding_is_deterministic_and_normalized() -> None:
    service = EmbeddingService(mode="hash")
    first = service.embed_one("退款政策七天内可申请")
    second = service.embed_one("退款政策七天内可申请")

    assert len(first) == 192
    assert first == second
    assert abs(sum(value * value for value in first) ** 0.5 - 1.0) < 1e-6


def test_hash_embedding_prefers_related_text() -> None:
    service = EmbeddingService(mode="hash")
    query = service.embed_one("退款政策")
    related = service.embed_one("退款政策：签收后七天内可申请")
    unrelated = service.embed_one("权限说明：管理员可以分配模块")

    assert _cosine(query, related) > _cosine(query, unrelated)


def test_backfill_recomputes_stale_dimension() -> None:
    state = _DatasetState("ds")
    stale = RetrievedChunk(text="退款政策", score=0.0, metadata={"_embedding": [0.1, 0.2]})
    fresh = RetrievedChunk(text="权限说明", score=0.0, metadata={"_embedding": [0.3, 0.4, 0.5]})
    state.chunks = [stale, fresh]

    changed = backfill_missing_embeddings(lambda text: [1.0, 0.0, 0.0], state)

    assert changed is True
    assert stale.metadata["_embedding"] == [1.0, 0.0, 0.0]
    assert fresh.metadata["_embedding"] == [0.3, 0.4, 0.5]


def test_backfill_keeps_matching_dimension() -> None:
    state = _DatasetState("ds")
    chunk = RetrievedChunk(text="退款政策", score=0.0, metadata={"_embedding": [0.1, 0.2]})
    state.chunks = [chunk]

    assert backfill_missing_embeddings(lambda text: [0.9, 0.1], state) is False
    assert chunk.metadata["_embedding"] == [0.1, 0.2]


@pytest.mark.parametrize(
    "bad",
    [
        ["NaN", 1], ["Infinity", 1], ["-Infinity", 1], [10**400, 1], ["bad", 1], ["1e400", 1],
        {"old": "data"}, "not-a-list", 42, True, {}, "", 0, False,
    ],
)
def test_backfill_repairs_invalid_matching_vector(bad) -> None:
    state = _DatasetState("ds")
    original = {"_embedding": bad, "_embedding_fingerprint": "model", "tenant_id": "t1"}
    chunk = RetrievedChunk(text="sample", score=0.0, metadata=original)
    state.chunks = [chunk]

    def embed(_text):
        return [0.3, 0.4]

    embed.embedding_fingerprint = "model"
    assert backfill_missing_embeddings(embed, state) is True
    assert chunk.metadata == {
        "_embedding": [0.3, 0.4], "_embedding_fingerprint": "model", "tenant_id": "t1",
    }
    assert original["_embedding"] == bad


@pytest.mark.parametrize(
    "bad", [["NaN", 1], {"old": "data"}, "not-a-list", 42, True, {}, "", 0, False, [], None]
)
@pytest.mark.parametrize("mode", ["no_io", "unavailable", "bad_dimension"])
def test_backfill_preserves_invalid_vector_without_compatible_replacement(mode, bad) -> None:
    state = _DatasetState("ds")
    original = {"_embedding": bad, "_embedding_fingerprint": "model", "tenant_id": "t1"}
    chunk = RetrievedChunk(text="sample", score=0.0, metadata=original)
    state.chunks = [chunk]
    calls = []

    def embed(text):
        calls.append(text)
        if text == "_dim_probe_":
            return [0.3, 0.4]
        return [] if mode == "unavailable" else [0.3]

    embed.embedding_fingerprint = "model"
    assert backfill_missing_embeddings(embed, state, allow_model_io=mode != "no_io") is False
    assert chunk.metadata == original
    assert calls == ([] if mode == "no_io" else ["_dim_probe_", "sample"])

@pytest.mark.parametrize(
    "bad",
    [
        ["NaN", 1], ["Infinity", 1], ["-Infinity", 1], [10**400, 1], ["1e400", 1],
        ["bad", 1], {"old": "data"}, "", 0, False,
    ],
)
def test_invalid_projection_retains_previous_pg_rows(bad) -> None:
    state = _DatasetState("ds")
    state.chunks = [
        RetrievedChunk(text="bad", score=0.0, metadata={"_embedding": bad}),
        RetrievedChunk(text="valid", score=0.0, metadata={"_embedding": [1, 2]}),
    ]
    backend = Mock(backend_name="pgvector")
    vector = VectorIndexService(backend=backend, embedder=None)
    assert vector._expected_projection_chunks(state) is None
    vector._sync_vector_index_locked(state)
    backend.replace_dataset.assert_not_called()
    assert state.index["vector_backend_sync_status"] == "failed"
    assert "vector_backend_synced_chunks" not in state.index
    assert state.chunks[0].metadata["_embedding"] == bad
    backend.backend_name = "sqlite_vector"
    assert vector._expected_projection_chunks(state) == 2


def test_projection_counts_valid_and_absent_vectors_by_backend() -> None:
    state = _DatasetState("ds")
    state.chunks = [
        RetrievedChunk(text="valid", score=0.0, metadata={"_embedding": [1, 2]}),
        RetrievedChunk(text="missing", score=0.0, metadata={}),
    ]
    backend = Mock(backend_name="pgvector")
    vector = VectorIndexService(backend=backend, embedder=None)
    assert vector._expected_projection_chunks(state) == 1
    backend.backend_name = "sqlite_vector"
    assert vector._expected_projection_chunks(state) == 2
