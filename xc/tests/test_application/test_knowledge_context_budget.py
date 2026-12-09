"""问答上下文预算：提示词证据按预算截断，避免超出平台模型上下文。"""

from __future__ import annotations

import re

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from app.application.dataset_rag.models import DatasetAccessContext
from app.application.dataset_rag_app_service import DatasetRagApplicationService
from app.fastapi_routes.knowledge.document_routes import DocumentRoutes

_LONG_TEXT = "退款政策：签收后七天内可以申请退款，审核通过后原路退回。" * 90


def _service(tmp_path) -> DatasetRagApplicationService:
    return DatasetRagApplicationService(
        storage_path=tmp_path / "datasets.json",
        embedder=None,
        rebuild_workers_enabled=False,
        vector_index_backend_name="none",
    )


def _ctx() -> DatasetAccessContext:
    return DatasetAccessContext(
        actor_id="alice",
        tenant_id="t1",
        permissions=frozenset({"dataset.read", "dataset.write"}),
        is_admin=False,
    )


def _seed(service: DatasetRagApplicationService) -> None:
    result = service.ingest_document(
        dataset_id="kb",
        source="退款.md",
        text=_LONG_TEXT,
        tenant_id="t1",
        chunk_strategy="fixed",
        chunk_size=400,
        chunk_overlap=0,
        access_context=_ctx(),
    )
    assert result["success"] is True


def test_answer_truncates_prompt_to_budget(tmp_path) -> None:
    service = _service(tmp_path)
    _seed(service)
    prompts: list[str] = []

    def _llm(_query: str, prompt: str) -> str:
        prompts.append(prompt)
        return "七天内可退款 [1]"

    result = service.answer(
        dataset_id="kb",
        query="退款几天内可以申请？",
        top_k=5,
        tenant_id="t1",
        access_context=_ctx(),
        llm_call=_llm,
        max_context_chars=800,
    )

    assert result["success"] is True
    assert result["context_truncated"] is True
    assert 0 < result["context_chars"] <= 800
    assert prompts and len(prompts[0]) < len(_LONG_TEXT)

    relaxed = service.answer(
        dataset_id="kb",
        query="退款几天内可以申请？",
        top_k=5,
        tenant_id="t1",
        access_context=_ctx(),
        llm_call=_llm,
        max_context_chars=200_000,
    )
    assert relaxed["context_truncated"] is False
    assert relaxed["context_chars"] > result["context_chars"]


def test_environment_default_budget(tmp_path, monkeypatch) -> None:
    service = _service(tmp_path)
    _seed(service)
    monkeypatch.setenv("XCAGI_KB_MAX_CONTEXT_CHARS", "600")

    result = service.answer(
        dataset_id="kb",
        query="退款几天内可以申请？",
        top_k=5,
        tenant_id="t1",
        access_context=_ctx(),
        llm_call=lambda _q, _p: "七天内可退款 [1]",
    )

    assert result["context_chars"] <= 600
    assert result["context_truncated"] is True


def test_multi_answer_honours_budget(tmp_path) -> None:
    service = _service(tmp_path)
    _seed(service)

    result = service.multi_answer(
        dataset_ids=["kb"],
        query="退款几天内可以申请？",
        top_k=5,
        tenant_id="t1",
        access_context=_ctx(),
        llm_call=lambda _q, _p: "七天内可退款 [1]",
        max_context_chars=700,
    )

    assert result["context_chars"] <= 700
    assert result["context_truncated"] is True


def test_route_forwards_budget_and_validates_range() -> None:
    calls: list[dict] = []

    def _dispatch(**kwargs):
        calls.append(kwargs)
        return JSONResponse({"success": True})

    routes = DocumentRoutes(dispatch=lambda: _dispatch, uploads=lambda: None)
    app = FastAPI()
    app.include_router(routes.ingestion)
    client = TestClient(app, raise_server_exceptions=False)

    accepted = client.post("/datasets/kb/query", json={"query": "退款", "max_context_chars": 1200})
    rejected = client.post(
        "/datasets/kb/query", json={"query": "退款", "max_context_chars": 300_000}
    )

    assert accepted.status_code == 200
    assert calls[0]["params"]["max_context_chars"] == 1200
    assert rejected.status_code == 422


def _citation_budget_result(chunk_count: int) -> dict:
    return {
        "success": True,
        "answer_grounded": True,
        "query": "证据",
        "chunks": [
            {
                "text": "证据" * 250,
                "score": 1.0,
                "source": "hybrid",
                "chunk_index": i,
                "char_start": i * 500,
                "char_end": (i + 1) * 500,
                "metadata": {"document_id": f"doc-{i}", "context": "扩展" * 250},
            }
            for i in range(chunk_count)
        ],
    }


@pytest.mark.parametrize(
    ("chunk_count", "budget", "truncated"),
    [(2, 500, True), (2, 1000, False), (30, 10000, True), (30, 20000, False)],
)
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.asyncio
async def test_citations_only_bind_emitted_evidence(
    tmp_path, monkeypatch, chunk_count, budget, truncated, streaming
) -> None:
    service = _service(tmp_path)
    source = _citation_budget_result(chunk_count)
    prompts = []

    def model(_query, prompt):
        prompts.append(prompt)
        return "回答 " + "".join(f"[{i}]" for i in range(1, chunk_count + 2))

    async def stream(query, prompt):
        yield model(query, prompt)

    if streaming:
        monkeypatch.setattr(service, "query", lambda **_kwargs: source)
        events = [
            event
            async for event in service.stream_answer(
                dataset_id="kb", query="证据", max_context_chars=budget, llm_stream=stream
            )
        ]
        result = events[-1]["data"]
    else:
        result = service._synthesize_answer(
            source, llm_call=model, max_context_chars=budget
        )

    visible = [int(i) for i in re.findall(r"(?m)^  \[(\d+)\]", prompts[0])]
    assert visible
    if truncated:
        assert len(visible) < chunk_count
    else:
        assert len(visible) == chunk_count
    assert result["context_truncated"] is truncated
    assert [item["index"] for item in result["citations"]] == visible
    assert [item["index"] for item in result["answer_citation_occurrences"]] == visible
    for citation, index in zip(result["citations"], visible, strict=True):
        original = source["chunks"][index - 1]
        assert citation["text"] == original["text"]
        assert citation["document_id"] == original["metadata"]["document_id"]
        assert citation["char_range"] == [original["char_start"], original["char_end"]]


@pytest.mark.asyncio
async def test_empty_model_preserves_deterministic_evidence(tmp_path, monkeypatch) -> None:
    service = _service(tmp_path)
    source = _citation_budget_result(2)
    source["query"] = "证据[1][2]"
    source["chunks"][0]["text"] = "[1][2]" + source["chunks"][0]["text"]
    result = service._synthesize_answer(source, llm_call=lambda *_: "", max_context_chars=500)
    assert [item["index"] for item in result["citations"]] == [1]
    assert result["citations"][0]["text"] == source["chunks"][0]["text"]

    async def empty_stream(*_args):
        if False:
            yield ""

    monkeypatch.setattr(service, "query", lambda **_kwargs: source)
    events = [
        event
        async for event in service.stream_answer(
            dataset_id="kb", query="证据", max_context_chars=500, llm_stream=empty_stream
        )
    ]
    assert result["answer_citation_occurrences"] == [{"index": 1, "offset": len(result["answer"])}]
    assert events[-1]["data"]["answer_citation_occurrences"] == result["answer_citation_occurrences"]
    assert [item["index"] for item in events[-1]["data"]["citations"]] == [1]
    assert events[-1]["data"]["citations"][0]["text"] == source["chunks"][0]["text"]


def test_single_chunk_beyond_120_chars_and_long_source_url_preserve_facts(tmp_path) -> None:
    """Issue #2020: single chunk > 120 chars must not be silently truncated; long source_url must not drop evidence."""
    service = _service(tmp_path)
    long_fact_text = "背景说明。" * 30 + "最终批准金额：379元"
    source = _citation_budget_result(1)
    source["chunks"][0]["text"] = long_fact_text
    source["chunks"][0]["char_end"] = len(long_fact_text)
    source["chunks"][0]["metadata"]["context"] = long_fact_text
    source["chunks"][0]["source_url"] = "https://example.com/" + "a" * 3100

    prompts: list[str] = []

    def _llm(_query: str, prompt: str) -> str:
        prompts.append(prompt)
        return "批准金额为379元 [1]"

    result = service._synthesize_answer(source, llm_call=_llm, max_context_chars=6000)
    assert prompts, "LLM should receive non-empty grounded prompt"
    assert "最终批准金额：379元" in prompts[0]
    assert result["context_truncated"] is False
    assert result["context_chars"] == len(long_fact_text)
    assert [item["index"] for item in result["citations"]] == [1]

