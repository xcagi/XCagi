"""Exercise governed recall before the final result limit on both ranking paths."""

from unittest.mock import Mock

import pytest

from app.application import ai_feature_isolation, user_memory_vector_app_service as service
from app.application.user_memory import retrieve
from app.infrastructure.memory import semantic_projection


@pytest.mark.parametrize("space", ["semantic", "legacy_hash"])
@pytest.mark.parametrize(
    "prefix",
    ["personal-memory:v1:", "enterprise-memory:v1:", "global-preference:v1:"],
)
@pytest.mark.parametrize("top_k", [1, 3])
def test_governed_recall_filters_before_limit(monkeypatch, space, prefix, top_k):
    owner = prefix + "fixture"
    monkeypatch.setenv("XCAGI_USER_MEMORY_VECTOR_MAX_CHUNKS", "8")
    monkeypatch.setattr(ai_feature_isolation, "current_ai_feature_channel", lambda: None)
    monkeypatch.setattr(service, "_memory_safe", lambda content, metadata: (content, metadata))

    def hit(name, score, revision=1, source_owner=owner):
        return {
            "chunk_id": name,
            "content": name,
            "score": score,
            "metadata": {
                "source_memory_id": name,
                "source_revision": revision,
                "source_owner_id": source_owner,
            },
        }

    good = [hit(f"current-{i}", 0.8 - i * 0.1) for i in range(top_k)]
    ranked = [
        hit("revoked", 1.0),
        hit("stale", 0.99, revision=0),
        hit("other", 0.98, source_owner="other-owner"),
        *good,
    ]
    limits = []

    def candidates(limit):
        limits.append(limit)
        return ranked[:limit]

    def semantic_query(*args, **kwargs):
        return candidates(kwargs["top_k"]) if space == "semantic" else None

    monkeypatch.setattr(semantic_projection, "query_semantic_projection", semantic_query)
    store = Mock()
    store.query.side_effect = lambda **kwargs: candidates(kwargs["top_k"])
    # Use a controlled authority fixture: the production authority validator is
    # independently tested in the MemoryV2 suite.
    monkeypatch.setattr(
        retrieve,
        "filter_recalled_memories",
        lambda user_id, rows: [
            row
            for row in rows
            if row in good and row["metadata"]["source_owner_id"] == user_id
        ],
    )
    monkeypatch.setattr(retrieve, "relation_recall_hits", lambda *args: [])
    fallback = Mock(return_value=[])
    monkeypatch.setattr(retrieve, "recall_authoritative_memories", fallback)
    rag = service.UserMemoryRagApplicationService(vector_store=store, embedder=Mock())
    rag._use_semantic_projection = True

    result = rag.query(owner, "synonym", top_k=top_k, min_score=0.5)
    assert result["embedding_space"] == space
    assert result["hits"] == good
    assert limits == [8]
    fallback.assert_not_called()

    # Keep the original floor and fallback behavior.
    assert rag.query(owner, "synonym", top_k=top_k, min_score=0.95)["hits"] == []
    fallback.assert_called_once()
