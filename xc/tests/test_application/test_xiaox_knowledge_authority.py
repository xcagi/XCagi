"""Regression: real persisted knowledge is recalled through goal admission, not a parallel chat RAG service."""

from types import SimpleNamespace

import pytest

from app.application.agent_orchestrator.run_models import AgentRun
from app.application.agent_runtime.goal_admission import (
    attach_context_evidence,
    prepare_runtime_goal,
)
from app.application.dataset_rag_app_service import DatasetRagApplicationService
from app.infrastructure.xiaox.binding import XiaoxBinding
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


@pytest.mark.parametrize(
    "tenant_id, permissions, expected, forbidden",
    [
        (8, ["dataset.read"], "OWN8", "OWN9"),
        (9, ["dataset.read"], "OWN9", "OWN8"),
        (8, [], "", "OWN8"),
    ],
)
def test_goal_recall_uses_persisted_dataset_and_live_acl(
    tmp_path, monkeypatch, trusted_actor, tenant_id, permissions, expected, forbidden
):
    def open_service():
        return DatasetRagApplicationService(
            storage_path=tmp_path / "knowledge.json",
            vector_index_path=tmp_path / "vectors.sqlite",
            vector_index_backend_name="sqlite",
            rebuild_workers_enabled=False,
            embedder=lambda _text: [1.0, 0.0],
        )

    service = open_service()
    for tenant, marker in ((8, "OWN8"), (9, "OWN9")):
        receipt = service.ingest_document(
            dataset_id="shared-name",
            tenant_id=str(tenant),
            source=f"policy-{tenant}.md",
            text=f"policycode returns policy: {marker}",
            chunk_strategy="fixed",
        )
        assert receipt["success"] is True

    # Reopen the actual persisted knowledge authority, not a mock query result.
    service = open_service()
    monkeypatch.setattr(
        "app.application.dataset_rag_app_service.get_dataset_rag_app_service",
        lambda: service,
    )
    # Keep unrelated personal memory and model calls out of this knowledge-only test.
    monkeypatch.setattr(
        "app.domain.shared_services.user_memory_service.get_user_memory_service",
        lambda: SimpleNamespace(
            format_memory_v2_for_prompt=lambda **kwargs: "无已确认记忆"
        ),
    )
    monkeypatch.setattr(
        "app.application.user_memory_vector_app_service.get_user_memory_rag_app_service",
        lambda: SimpleNamespace(query=lambda **kwargs: {"hits": []}),
    )

    def no_model(*args, **kwargs):
        raise AssertionError("knowledge admission must not invoke a model directly")

    monkeypatch.setattr("openai.OpenAI", no_model)
    actor = trusted_actor(
        tenant_id=tenant_id,
        role="knowledge-reader" if permissions else "knowledge-denied",
        permissions=permissions,
    )
    run = AgentRun(user_id=str(actor.user_id), message="解释这份知识记录 policycode")
    run.metadata.update(
        runtime_context={**actor.context, "knowledge_dataset_id": "shared-name"},
        _xiaox_input_data={"tenant_id": "999", "permissions": ["dataset.admin"]},
        xiaox_runtime={},
    )
    contract = prepare_runtime_goal(XiaoxBinding(run)).contract
    [evidence] = [
        item for item in contract["request"]["context_evidence"]
        if item["source"] == "dataset_rag"
    ]
    assert forbidden not in str(evidence)
    if expected:
        assert evidence["status"] == "completed"
        assert any(expected in row["text"] for row in evidence["chunks"])
    else:
        assert evidence["status"] == "unavailable"
        assert evidence.get("chunks", []) == []
        assert evidence.get("citations", []) == []
        assert "OWN9" not in str(evidence)

    attach_context_evidence(run, contract)
    attach_context_evidence(run, contract)
    [call] = run.retrieval_calls
    assert call.retriever == "dataset_rag"
    assert call.source == "shared-name"
    assert call.chunks == evidence.get("chunks", [])
    assert call.metadata["authority"] == "context_only"
    assert call.status == ("completed" if expected else "failed")
