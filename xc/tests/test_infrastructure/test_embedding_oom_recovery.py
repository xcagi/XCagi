"""Original inference and SQLite recall retain their vector-space boundary on OOM."""

import sys
from copy import deepcopy
from types import ModuleType
from unittest.mock import MagicMock

import pytest

from app.application.user_memory_vector_app_service import UserMemoryRagApplicationService
from app.infrastructure.llm.embedding_service import EmbeddingService
from app.infrastructure.persistence.user_memory_vector_store import SQLiteUserMemoryVectorStore
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.test_application.test_recallable_memory_ownership import capture
from tests.test_application.test_recallable_memory_ownership import memory as memory


class LoadedBackendOOM(RuntimeError):
    """Optional-backend type port; actual torch types are also checked separately."""


@pytest.fixture
def loaded_torch(monkeypatch):
    backend = ModuleType("torch")
    backend.OutOfMemoryError = LoadedBackendOOM
    monkeypatch.setitem(sys.modules, "torch", backend)
    return LoadedBackendOOM


def _exercise_projection(tmp_path, monkeypatch, mode, stage, error_type):
    store = SQLiteUserMemoryVectorStore(str(tmp_path / "memory.sqlite"))
    service = UserMemoryRagApplicationService(store, recall_validator=lambda hits: hits)
    count = 33 if stage == "second_batch" else 1
    for owner in ("original-owner", "other-owner"):
        store.create_or_update_index(owner, owner)
        store.upsert_chunks(
            owner,
            [
                {
                    "chunk_id": f"{owner}-{index}",
                    "content": f"{owner} original memory {index}",
                    "embedding": service._embedder.embed_query("original memory"),
                    "metadata": {"source_owner_id": owner, "source_memory_id": str(index)},
                }
                for index in range(count)
            ],
        )
    with store._get_conn() as db:
        original = list(db.execute("SELECT * FROM user_memory_vector_chunks ORDER BY chunk_id"))
    embedder = EmbeddingService(mode=mode)
    embedder._dim_cache = 3
    model = MagicMock()
    if mode == "local":
        embedder._model = model
        method = model.encode
    else:
        embedder._fastembed_model = model
        method = model.embed
    fingerprint = embedder.embedding_fingerprint
    calls = 0
    fail_at = {"query": 1, "batch": 2, "second_batch": 3}[stage]

    def infer(texts):
        nonlocal calls
        calls += 1
        if calls == fail_at:
            raise error_type("injected inference failure")
        return [[1.0, 0.0, 0.0] for _ in texts]

    method.side_effect = infer
    monkeypatch.setattr(
        "app.infrastructure.memory.semantic_projection.get_default_embedding_service",
        lambda: embedder,
    )
    hash_query = MagicMock(wraps=service._embedder.embed_query)
    monkeypatch.setattr(service._embedder, "embed_query", hash_query)
    result = service.query("original-owner", "original memory")
    assert result["success"] and result["embedding_space"] == "legacy_hash"
    assert result["hits"] and all(
        hit["chunk_id"].startswith("original-owner-") for hit in result["hits"]
    )
    hash_query.assert_called_once_with("original memory")
    with store._get_conn() as db:
        assert (
            list(db.execute("SELECT * FROM user_memory_vector_chunks ORDER BY chunk_id"))
            == original
        )
        assert db.execute("SELECT COUNT(*) FROM user_memory_semantic_vectors").fetchone()[0] == 0
    assert embedder.embedding_fingerprint == fingerprint and embedder.mode == mode
    assert embedder._dim_cache == 3
    assert (embedder._model if mode == "local" else embedder._fastembed_model) is model

    # Recovery keeps the configured model and rebuilds only its non-authoritative projection.
    method.side_effect = lambda texts: [[1.0, 0.0, 0.0] for _ in texts]
    recovered = service.query("original-owner", "original memory")
    assert recovered["success"] and recovered["embedding_space"] == "semantic"
    assert recovered["hits"] and all(
        hit["chunk_id"].startswith("original-owner-") for hit in recovered["hits"]
    )
    hash_query.assert_called_once()
    with store._get_conn() as db:
        assert (
            list(db.execute("SELECT * FROM user_memory_vector_chunks ORDER BY chunk_id"))
            == original
        )
        assert (
            db.execute("SELECT COUNT(*) FROM user_memory_semantic_vectors").fetchone()[0] == count
        )


@pytest.mark.parametrize("mode", ["local", "fastembed"])
@pytest.mark.parametrize("stage", ["query", "batch", "second_batch"])
@pytest.mark.parametrize("error_type", [MemoryError, ValueError])
def test_original_projection_resource_fallback_and_recovery(
    tmp_path, monkeypatch, mode, stage, error_type
):
    _exercise_projection(tmp_path, monkeypatch, mode, stage, error_type)


@pytest.mark.parametrize("stage", ["query", "batch", "second_batch"])
def test_loaded_torch_oom_uses_original_hash_space(tmp_path, monkeypatch, loaded_torch, stage):
    _exercise_projection(tmp_path, monkeypatch, "local", stage, loaded_torch)


@pytest.mark.parametrize("mode", ["local", "fastembed"])
@pytest.mark.parametrize("error_type", [RuntimeError, TypeError, AttributeError])
def test_unclassified_inference_errors_still_propagate(mode, error_type, loaded_torch):
    service = EmbeddingService(mode=mode)
    model = MagicMock()
    if mode == "local":
        service._model = model
        model.encode.side_effect = error_type("not a known resource failure")
    else:
        service._fastembed_model = model
        model.embed.side_effect = error_type("not a known resource failure")
    with pytest.raises(error_type):
        service.embed(["input"])


def test_resource_handling_does_not_import_optional_torch(monkeypatch):
    monkeypatch.delitem(sys.modules, "torch", raising=False)
    service = EmbeddingService(mode="local")
    service._model = MagicMock()
    service._model.encode.side_effect = MemoryError("injected")
    assert service.embed(["input"]) == []
    assert "torch" not in sys.modules


@pytest.mark.parametrize("stage", ["query", "batch"])
def test_governed_authority_and_original_capture_survive_oom(
    memory, monkeypatch, loaded_torch, stage
):
    from app.application.agent_task_context import scoped_personal_memory_id
    from app.domain.shared_services.user_memory_service import get_user_memory_service

    _, context, namespace, store, rag = memory
    capture(namespace, context)
    owner = scoped_personal_memory_id(context)
    authority = get_user_memory_service()
    original = deepcopy(authority.list_memories(owner))
    assert original
    embedder = EmbeddingService(mode="local")
    embedder._dim_cache = 3
    embedder._model = MagicMock()
    calls = 0

    def infer(texts):
        nonlocal calls
        calls += 1
        if calls == (1 if stage == "query" else 2):
            raise loaded_torch("injected inference failure")
        return [[1.0, 0.0, 0.0] for _ in texts]

    embedder._model.encode.side_effect = infer
    monkeypatch.setattr(
        "app.infrastructure.memory.semantic_projection.get_default_embedding_service",
        lambda: embedder,
    )
    result = rag.query(owner, "简洁报告")
    assert result["embedding_space"] == "legacy_hash" and result["hits"]
    assert authority.list_memories(owner) == original
    with store._get_conn() as db:
        assert db.execute("SELECT COUNT(*) FROM user_memory_semantic_vectors").fetchone()[0] == 0
    embedder._model.encode.side_effect = lambda texts: [[1.0, 0.0, 0.0] for _ in texts]
    recovered = rag.query(owner, "简洁报告")
    assert recovered["embedding_space"] == "semantic" and recovered["hits"]
    assert authority.list_memories(owner) == original
