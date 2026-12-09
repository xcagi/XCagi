"""Actual provider normalization used by the public SSE route."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from modstore_server import llm_chat_providers as adapters
from modstore_server import llm_chat_proxy as proxy
from modstore_server import llm_litellm_router as router


@pytest.mark.parametrize("provider", ["openai", "anthropic", "minimax", "google"])
@pytest.mark.asyncio
async def test_public_provider_stream_separates_private_trace_before_completion(
    monkeypatch, provider
):
    monkeypatch.setattr(router, "stream_events", lambda *a, **kw: None)
    release = asyncio.Event()
    received = []
    requests = []
    if provider in {"anthropic", "minimax"}:
        private = {
            "type": "content_block_delta",
            "delta": {"type": "thinking_delta", "thinking": "private"},
        }
        visible = {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "正文"}}
        ended = {"type": "message_delta", "delta": {"stop_reason": "end_turn"}}
    elif provider == "google":
        private = {"candidates": [{"content": {"parts": [{"thought": True, "text": "private"}]}}]}
        visible = {"candidates": [{"content": {"parts": [{"text": "正文"}]}}]}
        ended = {"candidates": [{"finishReason": "STOP"}]}
    else:
        private = {"choices": [{"delta": {"reasoning_content": "private"}}]}
        visible = {"choices": [{"delta": {"content": "正文"}}]}
        ended = {"choices": [{"delta": {}, "finish_reason": "stop"}]}

    async def lines():
        for chunk in (private, visible):
            yield "data: " + json.dumps(chunk)
        await release.wait()
        yield "data: " + json.dumps(ended)

    @asynccontextmanager
    async def response(url, key, headers, body, *, stream, **kwargs):
        requests.append(url)
        assert stream and (body.get("stream") is True or ":streamGenerateContent?alt=sse" in url)
        if provider == "openai":
            assert body["response_format"] == {"type": "json_object"}
        yield SimpleNamespace(status_code=200, headers={}, aiter_lines=lines)

    monkeypatch.setattr(adapters, "llm_http_response", response)
    events = proxy.chat_dispatch_stream(
        provider,
        api_key="sk-cp-test" if provider == "minimax" else "test-key",
        base_url=None,
        model="test-model",
        messages=[{"role": "user", "content": "问题"}],
        on_reasoning=received.append,
        response_format={"type": "json_object"} if provider == "openai" else None,
    )
    try:
        assert await asyncio.wait_for(anext(events), 2) == {"type": "delta", "delta": "正文"}
        assert received == ["private"]
        release.set()
        assert [event async for event in events] == [
            {
                "type": "finish",
                "finish_reason": "end_turn" if provider in {"minimax", "anthropic"} else "stop",
            },
        ]
        assert len(requests) == 1
    finally:
        await events.aclose()


def test_router_never_includes_reasoning_in_public_delta():
    received = []
    chunk = SimpleNamespace(
        choices=[
            SimpleNamespace(
                delta=SimpleNamespace(reasoning_content="private", content="正文"),
                finish_reason="stop",
            )
        ]
    )
    assert router._stream_delta_events(chunk, {}, received.append) == [
        {"type": "delta", "delta": "正文"},
        {"type": "finish", "finish_reason": "stop"},
    ]
    assert received == ["private"]


def test_public_router_rejects_unrecognized_content_blocks():
    chunk = SimpleNamespace(
        choices=[
            SimpleNamespace(
                delta=SimpleNamespace(content=[{"type": "thinking", "thinking": "private"}]),
                finish_reason=None,
            )
        ]
    )
    with pytest.raises(ValueError, match="正文格式"):
        router._stream_delta_events(chunk, {}, lambda _trace: None)
