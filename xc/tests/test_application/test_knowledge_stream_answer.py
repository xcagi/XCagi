"""知识库流式答案：事件顺序、拒答、无模型回退与 SSE 路由。"""

from __future__ import annotations

import asyncio
import json
import threading
from contextvars import ContextVar
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.application.dataset_rag.models import DatasetAccessContext
from app.application.dataset_rag_app_service import DatasetRagApplicationService


def _ctx() -> DatasetAccessContext:
    return DatasetAccessContext(
        actor_id="alice",
        tenant_id="t1",
        permissions=frozenset({"dataset.read", "dataset.write"}),
        is_admin=False,
    )


def _service(tmp_path) -> DatasetRagApplicationService:
    return DatasetRagApplicationService(
        storage_path=tmp_path / "datasets.json",
        embedder=None,
        rebuild_workers_enabled=False,
        vector_index_backend_name="none",
    )


async def _events(service: DatasetRagApplicationService, query: str, **kwargs):
    return [
        event
        async for event in service.stream_answer(
            dataset_id="kb",
            query=query,
            tenant_id="t1",
            access_context=_ctx(),
            **kwargs,
        )
    ]


class FakeViews:
    async def stream_answer(self, dataset_id, request, payload):
        yield {"event": "meta", "data": {"query": payload.query}}
        yield {"event": "delta", "data": {"text": "退"}}
        yield {"event": "done", "data": {"answer": "退款"}}

    def status_all(self, request):
        return {}


async def _tokens(_query: str, _prompt: str):
    yield "退款"
    yield "流程"


@pytest.mark.asyncio
async def test_stream_answer_emits_deltas_and_done(tmp_path) -> None:
    service = _service(tmp_path)
    service.ingest_document(
        dataset_id="kb",
        source="退款.md",
        text="退款流程需要审核退款申请并核对金额，审核后原路退回。",
        tenant_id="t1",
        access_context=_ctx(),
    )

    events = await _events(service, "退款流程", llm_stream=_tokens)

    assert [event["event"] for event in events] == ["meta", "delta", "delta", "done"]
    assert events[0]["data"]["chunk_count"] >= 1
    assert events[1]["data"]["text"] == "退款"
    assert events[3]["data"]["answer"]
    assert service.query_gaps("kb", access_context=_ctx())["total"] == 0


@pytest.mark.asyncio
async def test_stream_answer_refuses_out_of_domain(tmp_path) -> None:
    service = _service(tmp_path)
    service.ingest_document(
        dataset_id="kb",
        source="退款.md",
        text="退款流程需要审核退款申请并核对金额。",
        tenant_id="t1",
        access_context=_ctx(),
    )

    events = await _events(service, "红烧肉怎么做")

    assert [event["event"] for event in events] == ["meta", "delta", "done"]
    assert events[2]["data"]["no_answer"] is True
    assert events[2]["data"]["citations"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("success", "chunks", "expected_count"),
    [(True, [{"text": "weak evidence"}], 1), (True, [], 1), (False, [], 0)],
)
async def test_stream_refusal_records_gap_once(
    tmp_path, monkeypatch, success, chunks, expected_count
) -> None:
    service = _service(tmp_path)
    monkeypatch.setattr(
        service._retrieval,
        "query",
        lambda **kwargs: {
            "success": success,
            "chunks": chunks,
            "answer_grounded": False,
            "message": "internal retrieval diagnostic",
            "tenant_id": "t1",
            "query": kwargs["query"],
        },
    )
    events = await _events(service, "原始问题")
    if success:
        assert events[-1]["event"] == "done" and events[-1]["data"]["no_answer"] is True
    else:
        assert [item["event"] for item in events] == ["meta", "error"]
        assert events[0]["data"]["success"] is False
        assert events[-1]["data"]["message"] and "internal retrieval diagnostic" not in str(events)
    reopened = _service(tmp_path)
    gaps = reopened.query_gaps("kb", access_context=_ctx())
    assert gaps["total"] == expected_count
    if expected_count:
        assert [(row["query"], row["count"]) for row in gaps["gaps"]] == [("原始问题", 1)]


@pytest.mark.asyncio
async def test_stream_low_relevance_gap_survives_disconnect_and_rewrite(tmp_path, monkeypatch) -> None:
    service = _service(tmp_path)
    from app.infrastructure.llm import query_rewrite

    monkeypatch.setattr(query_rewrite, "rewrite_query", lambda *_: "改写后的问题")
    monkeypatch.setattr(
        service._retrieval,
        "query",
        lambda **kwargs: {
            "success": True,
            "chunks": [{"text": "weak evidence"}],
            "answer_grounded": False,
            "tenant_id": "t1",
            "query": kwargs["query"],
        },
    )
    history = [{"role": "user", "content": "上一条"}]
    stream = service.stream_answer(
        dataset_id="kb", query="原始问题", access_context=_ctx(), history=history
    )
    assert (await anext(stream))["data"]["query"] == "改写后的问题"
    await stream.aclose()
    await _events(service, "原始问题", history=history)
    reopened = _service(tmp_path)
    gaps = reopened.query_gaps("kb", access_context=_ctx())
    assert [(row["query"], row["count"]) for row in gaps["gaps"]] == [("原始问题", 2)]
    other = DatasetAccessContext(
        actor_id="bob", tenant_id="t2", permissions=frozenset({"dataset.read"}), is_admin=False
    )
    assert reopened.query_gaps("kb", access_context=other)["total"] == 0


@pytest.mark.asyncio
async def test_stream_answer_falls_back_without_model(tmp_path) -> None:
    service = _service(tmp_path)
    service.ingest_document(
        dataset_id="kb",
        source="退款.md",
        text="退款流程需要审核退款申请并核对金额。",
        tenant_id="t1",
        access_context=_ctx(),
    )

    async def _empty(_query: str, _prompt: str):
        if False:
            yield ""

    events = await _events(service, "退款流程", llm_stream=_empty)

    deltas = [event["data"]["text"] for event in events if event["event"] == "delta"]
    assert deltas
    assert events[-1]["event"] == "done"
    assert events[-1]["data"]["answer"]


def test_stream_route_emits_sse() -> None:
    from app.fastapi_routes.knowledge.view_routes import DatasetViewRoutes

    routes = DatasetViewRoutes(views=lambda: FakeViews())
    app = FastAPI()
    app.include_router(routes.router)
    client = TestClient(app, raise_server_exceptions=False)

    response = client.post("/datasets/kb/query/stream", json={"query": "退款"})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    body = response.text
    assert "event: meta" in body
    assert "event: done" in body
    blocks = [block for block in body.split("\n\n") if block.strip()]
    done_block = next(block for block in blocks if block.startswith("event: done"))
    done_data = json.loads(
        next(line for line in done_block.splitlines() if line.startswith("data: "))[6:]
    )
    assert done_data["answer"] == "退款"


def test_stream_route_redacts_internal_errors_and_logs_for_operators(caplog) -> None:
    from app.fastapi_routes.knowledge.view_routes import DatasetViewRoutes

    class FailedViews(FakeViews):
        async def stream_answer(self, *_args):
            yield {"event": "meta", "data": {}}
            raise ConnectionError("upstream secret-key at /private/customer.sqlite")

    app = FastAPI()
    app.include_router(DatasetViewRoutes(views=lambda: FailedViews()).router)
    with TestClient(app) as client:
        response = client.post("/datasets/kb/query/stream", json={"query": "退款"})
    assert response.status_code == 200 and "event: error" in response.text
    assert "请稍后重试" in response.text
    assert "secret-key" not in response.text and "/private/" not in response.text
    assert "Knowledge answer stream failed" in caplog.text


@pytest.mark.parametrize("error_type", [TimeoutError, ConnectionError])
@pytest.mark.parametrize("partial", [False, True])
def test_default_provider_stream_interruption_terminal(tmp_path, monkeypatch, error_type, partial):
    from app.fastapi_routes.knowledge.view_routes import DatasetViewRoutes
    from app.infrastructure.llm import knowledge_answer

    class Provider:
        async def stream_chat_completion(self, *_args, **_kwargs):
            if partial:
                yield {"choices": [{"delta": {"content": "退款条件是"}}]}
            raise error_type("private upstream diagnostic")

    monkeypatch.delenv("XCAGI_KB_ANSWER_LLM", raising=False)
    monkeypatch.setattr(knowledge_answer, "platform_provider", lambda: Provider())
    service = _service(tmp_path)
    service.ingest_document(
        dataset_id="kb",
        source="退款.md",
        text="退款流程需要审核退款申请并核对金额，审核后原路退回。",
        tenant_id="t1",
        access_context=_ctx(),
    )

    class ServiceViews(FakeViews):
        async def stream_answer(self, dataset_id, request, payload):
            async for event in service.stream_answer(
                dataset_id=dataset_id,
                query=payload.query,
                tenant_id="t1",
                access_context=_ctx(),
            ):
                yield event

    app = FastAPI()
    app.include_router(DatasetViewRoutes(views=lambda: ServiceViews()).router)
    with TestClient(app) as client:
        response = client.post("/datasets/kb/query/stream", json={"query": "退款流程"})
    assert response.status_code == 200
    blocks = [block for block in response.text.split("\n\n") if block.strip()]
    names = [block.splitlines()[0] for block in blocks]
    if partial:
        assert names == ["event: meta", "event: delta", "event: error"]
        assert "退款条件是" in response.text
        assert "请稍后重试" in response.text
    else:
        assert names == ["event: meta", "event: delta", "event: done"]
        assert "审核" in response.text
    assert "private upstream diagnostic" not in response.text


@pytest.mark.asyncio
async def test_default_provider_stream_normal_completion(tmp_path, monkeypatch):
    from app.infrastructure.llm import knowledge_answer

    class Provider:
        async def stream_chat_completion(self, *_args, **_kwargs):
            yield "退款"
            yield {"choices": [{"delta": {"content": "流程需要审核"}}]}

    monkeypatch.delenv("XCAGI_KB_ANSWER_LLM", raising=False)
    monkeypatch.setattr(knowledge_answer, "platform_provider", lambda: Provider())
    service = _service(tmp_path)
    service.ingest_document(
        dataset_id="kb",
        source="退款.md",
        text="退款流程需要审核退款申请并核对金额。",
        tenant_id="t1",
        access_context=_ctx(),
    )
    events = await _events(service, "退款流程")
    assert [event["event"] for event in events] == ["meta", "delta", "delta", "done"]
    assert events[-1]["data"]["answer"] == "退款流程需要审核"


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["_query", "_prepare_answer_prompt"])
async def test_stream_sync_work_allows_event_loop_progress(tmp_path, monkeypatch, stage):
    service = _service(tmp_path)
    service.ingest_document(
        dataset_id="kb",
        source="退款.md",
        text="退款流程需要审核退款申请并核对金额。",
        tenant_id="t1",
        access_context=_ctx(),
    )
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    request_context = ContextVar("test_request_context", default="")
    original = getattr(service._answers, stage)
    loop_thread = threading.get_ident()

    def blocked(*args, **kwargs):
        assert request_context.get() == "alice/t1"
        loop.call_soon_threadsafe(started.set)
        assert release.wait(2), "synchronous work blocked the event loop"
        assert threading.get_ident() != loop_thread
        return original(*args, **kwargs)

    monkeypatch.setattr(service._answers, stage, blocked)
    token = request_context.set("alice/t1")
    task = asyncio.create_task(_events(service, "退款流程", llm_stream=_tokens))
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        assert not task.done()
        release.set()
        events = await asyncio.wait_for(task, timeout=5)
    finally:
        release.set()
        request_context.reset(token)
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    assert events[0]["event"] == "meta"
    assert events[-1]["event"] == "done"
    assert events[0]["data"]["chunk_count"] >= 1
