"""Regression: real persisted knowledge is recalled through goal admission, not a parallel chat RAG service."""

from types import SimpleNamespace

import pytest

from app.application.agent_orchestrator.run_models import AgentRun
from app.application.agent_runtime import recall_knowledge_context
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
        lambda: SimpleNamespace(format_memory_v2_for_prompt=lambda **kwargs: "无已确认记忆"),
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
    legacy = recall_knowledge_context(
        query="policycode", dataset_id="shared-name", runtime_context=actor.context
    )
    if expected:
        assert legacy["status"] == "completed"
        assert any(expected in row["text"] for row in legacy["chunks"])
    else:
        assert legacy["status"] == "failed" and legacy["chunks"] == []
    assert forbidden not in str(legacy)

    run = AgentRun(user_id=str(actor.user_id), message="解释这份知识记录 policycode")
    run.metadata.update(
        runtime_context={**actor.context, "knowledge_dataset_id": "shared-name"},
        _xiaox_input_data={"tenant_id": "999", "permissions": ["dataset.admin"]},
        xiaox_runtime={},
    )
    contract = prepare_runtime_goal(XiaoxBinding(run)).contract
    [evidence] = [
        item for item in contract["request"]["context_evidence"] if item["source"] == "dataset_rag"
    ]
    assert forbidden not in str(evidence)
    if expected:
        assert (
            evidence["citations"][0]["document_id"]
            == evidence["chunks"][0]["metadata"]["document_id"]
        )
        assert evidence["citations"][0]["source"] == f"policy-{tenant_id}.md"
        assert evidence["citations"][0]["document_version"] == 1
        chunk = evidence["chunks"][0]
        assert evidence["citations"][0]["char_range"] == [chunk["char_start"], chunk["char_end"]]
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


def test_read_only_goal_discovers_persisted_knowledge_and_renders_citations(
    tmp_path, monkeypatch, trusted_actor
):
    from app.application.agent_runtime.xiaox_runtime import _input_text
    from app.infrastructure.xiaox import hierarchy_tools

    def open_service():
        return DatasetRagApplicationService(
            storage_path=tmp_path / "knowledge.json",
            vector_index_path=tmp_path / "vectors.sqlite",
            vector_index_backend_name="sqlite",
            rebuild_workers_enabled=False,
            embedder=lambda _text: [1.0, 0.0],
        )

    service = open_service()
    actor = trusted_actor(tenant_id=8, permissions=["dataset.read"])
    for dataset, tenant, marker, meta in (
        ("travel", "8", "OWN-8", {}),
        ("travel", "8", "PRIVATE-88", {"acl": {"allow_actors": ["different-owner"]}}),
        ("travel", "9", "TENANT-9", {}),
        ("private-only", "8", "PRIVATE-ONLY", {"acl": {"allow_actors": ["different-owner"]}}),
        ("manual", "8", "MANUAL-8", {}),
    ):
        assert service.ingest_document(
            dataset_id=dataset,
            tenant_id=tenant,
            source=f"{marker}.md",
            text=f"报销审批流程规定：提交报销凭证 {marker}。",
            metadata=meta,
        )["success"]

    service = open_service()
    monkeypatch.setattr(
        "app.application.dataset_rag_app_service.get_dataset_rag_app_service", lambda: service
    )
    monkeypatch.setattr(
        "app.application.ai_chat.conversation_history.authorized_memory_context", lambda *_: None
    )
    run = AgentRun(user_id=str(actor.user_id), message="报销审批流程是什么？")
    run.metadata.update(runtime_context=actor.context, xiaox_runtime={})

    def prepare():
        return prepare_runtime_goal(XiaoxBinding(run)).contract

    contract = prepare()
    attach_context_evidence(run, contract)
    prompt = _input_text(run.message, [], {}, goal=contract)
    assert {"travel", "manual"} == {call.source for call in run.retrieval_calls}
    assert sum(len(call.chunks) for call in run.retrieval_calls) <= 5
    assert all(call.citations for call in run.retrieval_calls)
    assert "OWN-8.md" in prompt and "MANUAL-8.md" in prompt
    assert "PRIVATE-" not in prompt and "TENANT-9" not in prompt

    # The selected source is authoritative even when it is empty or denied.
    run.metadata["runtime_context"] = {
        **actor.context,
        "knowledge_dataset_id": "private-only",
        "dataset_id": "travel",
    }
    narrowed = prepare()
    assert "OWN-8" not in str(narrowed) and "PRIVATE-ONLY" not in str(narrowed)
    assert [
        item["dataset_id"]
        for item in narrowed["request"]["context_evidence"]
        if item["source"] == "dataset_rag"
    ] == ["private-only"]
    run.metadata["runtime_context"] = actor.context
    run.message = "请审批这张报销单，然后告诉我报销审批流程是什么？"
    assert not prepare()["request"]["context_evidence"]

    run.message = "你好吗？"
    assert not prepare()["request"]["context_evidence"]
    run.message = "报销审批流程是什么？"
    monkeypatch.setenv("XCAGI_RAG_ENABLED", "0")
    assert not prepare()["request"]["context_evidence"]
    monkeypatch.setenv("XCAGI_RAG_ENABLED", "1")
    monkeypatch.setattr(
        hierarchy_tools, "narrow_hierarchy_actions", lambda *_, **__: (None, None, [])
    )
    assert not prepare()["request"]["context_evidence"]


def test_partial_or_timed_out_discovery_leaves_an_unavailable_receipt(monkeypatch, trusted_actor):
    from threading import Event

    from app.application.dataset_rag import automatic_recall

    actor = trusted_actor(tenant_id=8, permissions=["dataset.read"])
    discovery = SimpleNamespace(
        recall_revision=lambda: (1, 2, 3, 4),
        status=lambda **_: {
            "success": True,
            "datasets": {
                "policies": {"document_count": 1},
                "travel": {"document_count": 1},
            },
        },
        multi_query=lambda **_: {
            "success": True,
            "failed_datasets": [{"dataset_id": "travel"}],
            "chunks": [
                {"dataset_id": "policies", "text": "ONLY_VISIBLE"},
                {"dataset_id": "travel", "text": "FAILED_LOOKUP"},
            ],
        },
    )
    monkeypatch.setattr(
        "app.application.dataset_rag_app_service.get_dataset_rag_app_service", lambda: discovery
    )
    monkeypatch.setattr(
        "app.application.ai_chat.conversation_history.authorized_memory_context", lambda *_: None
    )
    run = AgentRun(user_id=str(actor.user_id), message="报销审批流程是什么？")
    run.metadata.update(runtime_context=actor.context, xiaox_runtime={})
    contract = prepare_runtime_goal(XiaoxBinding(run)).contract
    attach_context_evidence(run, contract)
    assert [(call.source, call.status) for call in run.retrieval_calls] == [
        ("policies", "completed"),
        ("travel", "failed"),
    ]
    assert "ONLY_VISIBLE" in str(contract) and "FAILED_LOOKUP" not in str(contract)

    release = Event()

    def wait_for_service(**kwargs):
        release.wait(timeout=5)
        return {"success": True, "chunks": [{"dataset_id": "policies", "text": "TOO_LATE"}]}

    monkeypatch.setattr(discovery, "multi_query", wait_for_service)
    monkeypatch.setattr(automatic_recall, "_QUERY_TIMEOUT_SECONDS", 0.05)
    try:
        contract = prepare_runtime_goal(XiaoxBinding(run)).contract
    finally:
        release.set()
    evidence = [
        item for item in contract["request"]["context_evidence"] if item["source"] == "dataset_rag"
    ]
    assert len(evidence) == 2
    assert all(
        item["status"] == "unavailable" and not item["chunks"] and not item["citations"]
        for item in evidence
    )
    assert "TOO_LATE" not in str(contract)


def test_auto_goal_discovers_only_current_tenant_faq_and_cites_saved_identity(
    tmp_path, monkeypatch, trusted_actor
):
    from app.application.dataset_rag.automatic_recall import visible_dataset_ids
    from app.application.dataset_rag.models import DatasetAccessContext

    def reopen():
        return DatasetRagApplicationService(
            storage_path=tmp_path / "faq.json",
            embedder=None,
            vector_index_backend_name="none",
            rebuild_workers_enabled=False,
        )

    service = reopen()
    question = "报销审批流程是什么？"
    saved = service.set_qa_pairs(
        "faq", [{"question": question, "answer": "OWN_FAQ_8"}], tenant_id="8"
    )
    [pair] = saved["pairs"]
    assert service.set_qa_pairs(
        "other", [{"question": question, "answer": "OTHER_FAQ_9"}], tenant_id="9"
    )["success"]
    assert service.set_qa_pairs("empty", [], tenant_id="8")["success"]
    service = reopen()
    monkeypatch.setattr(
        "app.application.dataset_rag_app_service.get_dataset_rag_app_service", lambda: service
    )
    monkeypatch.setattr(
        "app.application.ai_chat.conversation_history.authorized_memory_context", lambda *_: None
    )
    reader = DatasetAccessContext(
        actor_id="reader", tenant_id="8", permissions=frozenset({"dataset.read"})
    )
    catalog = service.status(tenant_id="8", access_context=reader, include_documents=False)[
        "datasets"
    ]
    assert catalog["faq"]["qa_pair_count"] == 1 and catalog["other"]["qa_pair_count"] == 0
    assert "OWN_FAQ_8" not in str(catalog) and "OTHER_FAQ_9" not in str(catalog)
    assert visible_dataset_ids(catalog) == ["faq"]
    mixed = {**catalog, **{f"doc-{n:02d}": {"document_count": 1} for n in range(20)}}
    monkeypatch.setenv("XCAGI_KNOWLEDGE_DEFAULT_DATASET", "faq")
    assert visible_dataset_ids(mixed) == ["faq", *[f"doc-{n:02d}" for n in range(15)]]
    assert service.query(dataset_id="faq", tenant_id="8", query=question, access_context=reader)[
        "chunks"
    ]
    actor = trusted_actor(tenant_id=8, permissions=["dataset.read"])
    run = AgentRun(user_id=str(actor.user_id), message=question)
    run.metadata.update(runtime_context=actor.context, xiaox_runtime={})
    contract = prepare_runtime_goal(XiaoxBinding(run)).contract
    attach_context_evidence(run, contract)
    [call] = run.retrieval_calls
    assert call.source == "faq" and call.status == "completed"
    assert call.chunks and "OWN_FAQ_8" in call.chunks[0]["text"]
    assert call.citations[0]["qa_id"] == call.chunks[0]["metadata"]["qa_id"] == pair["qa_id"]
    assert "OTHER_FAQ_9" not in str(contract)
    assert service.set_qa_pairs("faq", [], tenant_id="8")["success"]
    assert not prepare_runtime_goal(XiaoxBinding(run)).contract["request"]["context_evidence"]
