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
        result = service._synthesize_answer(source, llm_call=model, max_context_chars=budget)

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
    assert (
        events[-1]["data"]["answer_citation_occurrences"] == result["answer_citation_occurrences"]
    )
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


async def _capture_budgeted_answer(service, source, monkeypatch, streaming):
    prompts = []

    def model(_query, prompt):
        prompts.append(prompt)
        return "只引用第二块的事实 [2]"

    async def stream(query, prompt):
        yield model(query, prompt)

    if streaming:
        monkeypatch.setattr(service, "query", lambda **_: source)
        events = [
            event
            async for event in service.stream_answer(
                dataset_id="kb",
                query="证据",
                max_context_chars=501,
                llm_stream=stream,
            )
        ]
        answer = events[-1]["data"]
    else:
        answer = service._synthesize_answer(source, llm_call=model, max_context_chars=501)
    return prompts, answer


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("single_character", [False, True])
@pytest.mark.asyncio
async def test_one_remaining_character_cannot_authorize_an_ellipsis_only_citation(
    tmp_path,
    monkeypatch,
    streaming,
    single_character,
):
    source = _citation_budget_result(2)
    text = "是" if single_character else "第二块唯一事实未进入剩余的一字预算"
    source["chunks"][1]["text"] = source["chunks"][1]["metadata"]["context"] = text
    prompts, answer = await _capture_budgeted_answer(
        _service(tmp_path), source, monkeypatch, streaming
    )
    assert len(prompts) == 1
    assert ("\n  [2]" in prompts[0]) is single_character
    assert [c["index"] for c in answer["citations"]] == ([2] if single_character else [])
    assert answer["context_chars"] == (501 if single_character else 500)
    assert answer["context_truncated"] is (not single_character)
    if not single_character:
        assert answer["answer_citation_occurrences"] == []


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("empty_formatter", [False, True])
@pytest.mark.asyncio
async def test_no_visible_body_refuses_without_model_and_reports_actual_budget(
    tmp_path,
    monkeypatch,
    streaming,
    empty_formatter,
):
    source = _citation_budget_result(1)
    if empty_formatter:
        from app.infrastructure.rag.citation_tracker import CitationTracker

        monkeypatch.setattr(
            CitationTracker,
            "format_for_prompt_with_stats",
            lambda *_a, **_kw: ("", 0, 0, True),
        )
    else:
        source["chunks"][0]["text"] = source["chunks"][0]["metadata"]["context"] = ""
    prompts, answer = await _capture_budgeted_answer(
        _service(tmp_path), source, monkeypatch, streaming
    )
    assert prompts == []
    assert answer["no_answer"] is True
    assert answer["answer_grounded"] is False
    assert answer["context_chars"] == 0
    assert answer["context_truncated"] is empty_formatter
    assert answer["citations"] == answer["answer_citation_occurrences"] == []


@pytest.mark.parametrize("mode", ["sync", "stream", "multi"])
@pytest.mark.parametrize("expand_section", [False, True])
@pytest.mark.parametrize("budget", [500, 6000, 200_000])
@pytest.mark.asyncio
async def test_real_retrieval_emits_actual_budgeted_body_in_each_answer_mode(
    tmp_path,
    mode,
    expand_section,
    budget,
):
    service = _service(tmp_path)
    fact = "最终批准金额：379元"
    section_start = "章节首部唯一标记。"
    source_url = "https://example.com/" + "a" * 3100
    ingested = service.ingest_document(
        dataset_id="kb",
        document_id="approved-amount",
        source=source_url,
        text="## 批准规则\n" + section_start + "背景说明。" * 600 + fact,
        tenant_id="t1",
        chunk_strategy="fixed",
        chunk_size=1024,
        chunk_overlap=0,
        access_context=_ctx(),
    )
    assert ingested["success"] is True
    if mode == "multi":
        other = service.ingest_document(
            dataset_id="other-kb",
            source="设备维护.md",
            text="每日检查设备。",
            tenant_id="t1",
            access_context=_ctx(),
        )
        assert other["success"] is True
    prompts = []

    def model(_query, prompt):
        prompts.append(prompt)
        return "仅据已提供正文回答 [1]"

    async def stream(query, prompt):
        yield model(query, prompt)

    args = {
        "query": "批准金额",
        "top_k": 1,
        "tenant_id": "t1",
        "access_context": _ctx(),
        "retrieval_mode": "keyword",
        "min_relevance": 0,
        "expand_section": expand_section,
        "max_context_chars": budget,
    }
    if mode == "sync":
        answer = service.answer(dataset_id="kb", **args, llm_call=model)
    elif mode == "multi":
        answer = service.multi_answer(dataset_ids=["kb", "other-kb"], **args, llm_call=model)
    else:
        events = [
            event
            async for event in service.stream_answer(dataset_id="kb", **args, llm_stream=stream)
        ]
        answer = events[-1]["data"]
    assert len(prompts) == 1
    bodies = re.findall(r"(?m)^  \[\d+\] .*?: (.*)$", prompts[0])
    assert bodies and answer["context_chars"] == sum(map(len, bodies))
    assert 0 < answer["context_chars"] <= budget
    assert len(prompts[0]) <= budget + 384
    assert answer["context_truncated"] is (budget == 500)
    if budget > 500:
        assert fact in prompts[0]
        assert (section_start in prompts[0]) is expand_section
    assert [c["document_id"] for c in answer["citations"]] == ["approved-amount"]
    assert [c["source_url"] for c in answer["citations"]] == [source_url]


@pytest.mark.parametrize(
    "case",
    [
        "legacy_a",
        "legacy_b",
        "faq",
        "missing_anchor",
        "prefix_collision",
        "different_end",
        "known_document",
        "first",
        "last",
        "other_document",
        "other_version",
        "no_siblings",
        "legacy_known_document",
    ],
)
def test_context_expansion_requires_exact_document_anchor(case: str) -> None:
    from app.application.dataset_rag.chunk_context import expanded_context, section_context
    from app.infrastructure.rag import RetrievedChunk

    def chunk(index, text, document="doc", version=1, end=None):
        return RetrievedChunk(
            text=text,
            score=0.0,
            chunk_index=index,
            char_start=index * 100,
            char_end=index * 100 + len(text) if end is None else end,
            metadata={
                "document_id": document,
                "document_version": version,
                "section": "Terms",
            },
        )

    left, hit, right = chunk(0, "left"), chunk(1, "hit"), chunk(2, "right")
    a, b = chunk(0, "Refund", None, None), chunk(1, "Warranty", None, None)
    prefix = "x" * 32
    old_left = chunk(0, "left", version=None)
    old_right = chunk(1, "right", version=None)
    cases = {
        "legacy_a": (a, [a, b], "Refund"),
        "legacy_b": (b, [a, b], "Warranty"),
        "faq": (chunk(0, "FAQ", None, None), [a, b], "FAQ"),
        "missing_anchor": (chunk(4, "missing"), [left, hit, right], "missing"),
        "prefix_collision": (
            chunk(1, prefix + "B"),
            [left, chunk(1, prefix + "A"), right],
            prefix + "B",
        ),
        "different_end": (chunk(1, "hit", end=999), [left, hit, right], "hit"),
        "known_document": (hit, [left, hit, right], "left\nhit\nright"),
        "first": (left, [left, hit, right], "left\nhit"),
        "last": (right, [left, hit, right], "hit\nright"),
        "other_document": (hit, [left, hit, chunk(2, "other", "other")], "left\nhit"),
        "other_version": (hit, [left, hit, chunk(2, "other", version=2)], "left\nhit"),
        "no_siblings": (hit, [], "hit"),
        "legacy_known_document": (old_left, [old_left, old_right], "left\nright"),
    }
    anchor, siblings, expected = cases[case]
    assert expanded_context(anchor, siblings) == expected
    if case not in {"first", "last"}:
        assert section_context(anchor, siblings) == expected
    else:
        assert section_context(anchor, siblings) == "left\nhit\nright"


@pytest.mark.parametrize("mode", ["window", "section", "sheet"])
@pytest.mark.parametrize("other_tenant", [False, True])
def test_context_expansion_preserves_tenant_identity(mode: str, other_tenant: bool) -> None:
    from app.application.dataset_rag.chunk_context import (
        _named_sheet_context,
        expanded_context,
        section_context,
    )
    from app.infrastructure.rag import RetrievedChunk

    def chunk(text, index, tenant):
        return RetrievedChunk(
            text=text,
            score=0.0,
            chunk_index=index,
            char_start=index * 100,
            char_end=index * 100 + len(text),
            metadata={
                "tenant_id": tenant,
                "document_id": "legacy-shared-id",
                "document_version": 1,
                "section": "Terms",
                "source": f"{tenant}.xlsx",
            },
        )

    hit = chunk("# sheet:Budget\nA" if mode == "sheet" else "hit", 0, "a")
    neighbor = chunk("neighbor", 1, "b" if other_tenant else "a")
    siblings = [hit, neighbor]
    expected = hit.text if other_tenant else hit.text + "\n" + neighbor.text
    if mode == "window":
        assert expanded_context(hit, siblings) == expected
    elif mode == "section":
        assert section_context(hit, siblings) == expected
    else:
        contexts = _named_sheet_context("Budget", [hit], siblings)
        assert contexts == [
            {"sheet": "Budget", "source": "a.xlsx", "text": expected, "truncated": False}
        ]


def test_shared_document_identity_cannot_anchor_another_tenant() -> None:
    from app.application.dataset_rag.chunk_context import expanded_context, section_context
    from app.infrastructure.rag import RetrievedChunk

    def chunk(text, index, tenant):
        return RetrievedChunk(
            text=text,
            score=0.0,
            chunk_index=index,
            char_start=index * 100,
            char_end=index * 100 + len(text),
            metadata={
                "tenant_id": tenant,
                "document_id": "legacy-shared-id",
                "document_version": 1,
                "section": "Terms",
            },
        )

    hit = chunk("hit", 1, "a")
    siblings = [chunk("left", 0, "a"), chunk("hit", 1, "b"), chunk("right", 2, "b")]
    assert expanded_context(hit, siblings) == "hit"
    assert section_context(hit, siblings) == "hit"
