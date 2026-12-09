"""引用回链测试：回答中的引用必须能定位到原文文档与字符区间。"""

from __future__ import annotations

import pytest

from app.application.dataset_rag.models import DatasetAccessContext
from app.application.dataset_rag_app_service import DatasetRagApplicationService

_TEXT = "退款政策：签收后七天内可以申请退款，审核通过后原路退回。" * 6


def _ctx() -> DatasetAccessContext:
    return DatasetAccessContext(
        actor_id="alice",
        tenant_id="t1",
        permissions=frozenset({"dataset.read", "dataset.write"}),
        is_admin=False,
    )


def test_answer_citations_carry_document_identity(tmp_path) -> None:
    service = DatasetRagApplicationService(
        storage_path=tmp_path / "datasets.json",
        embedder=None,
        rebuild_workers_enabled=False,
        vector_index_backend_name="none",
    )
    service.ingest_document(
        dataset_id="kb-refund",
        source="退款.md",
        text=_TEXT,
        tenant_id="t1",
        document_id="doc-refund",
        chunk_strategy="fixed",
        access_context=_ctx(),
    )

    result = service.answer(
        dataset_id="kb-refund",
        query="退款政策",
        top_k=3,
        tenant_id="t1",
        access_context=_ctx(),
        llm_call=lambda _question, _prompt: "签收后七天内可退款 [1]。",
    )

    citation = result["citations"][0]
    assert citation["document_id"] == "doc-refund"
    assert citation["source_url"] == "退款.md"
    assert isinstance(citation["char_range"], list) and len(citation["char_range"]) == 2
    assert citation["char_range"][0] <= citation["char_range"][1]


@pytest.mark.asyncio
@pytest.mark.parametrize("first, second", [(1, 2), (2, 1)])
async def test_verified_occurrences_match_sync_and_split_stream_after_trimming(tmp_path, first, second):
    service = DatasetRagApplicationService(
        storage_path=tmp_path / "datasets.json", embedder=None,
        rebuild_workers_enabled=False, vector_index_backend_name="none",
    )
    for document_id, addition in [("policy", "退款时限"), ("guide", "退款流程")]:
        service.ingest_document(
            dataset_id="kb", document_id=document_id, source=f"{document_id}.md",
            text=addition + _TEXT, tenant_id="t1", access_context=_ctx(),
        )
    query_args = dict(dataset_id="kb", query="退款政策", tenant_id="t1", access_context=_ctx(),
                      top_k=10, retrieval_mode="keyword", min_relevance=0)
    pieces = ["  [", f"{first}]甲😀[", f"{second}][{first}]。", "[999]  [", f"{second}] "]
    raw = "".join(pieces)

    async def stream(*_):
        for piece in pieces:
            yield piece

    sync = service.answer(**query_args, llm_call=lambda *_: raw)
    events = [e async for e in service.stream_answer(**query_args, llm_stream=stream)]
    done = events[-1]["data"]
    assert sync["answer"] == done["answer"] == "甲😀。"
    assert sync["raw"] == raw
    assert sync["citations"] == done["citations"]
    assert {c["dataset_id"] for c in done["citations"]} == {"kb"}
    assert sync["answer_citation_occurrences"] == done["answer_citation_occurrences"] == [
        {"index": first, "offset": 0}, {"index": second, "offset": 2},
        {"index": first, "offset": 2}, {"index": second, "offset": 3},
    ]
    for doc in ("policy", "guide"):
        assert service.update_document_acl(
            "kb", doc, acl={"deny_actors": ["alice"]}, access_context=_ctx()
        )["success"]
    for tenant in ("t1", "other"):
        denied = service.answer(**{**query_args, "tenant_id": tenant}, llm_call=lambda *_: raw)
        assert denied["citations"] == denied["answer_citation_occurrences"] == []
