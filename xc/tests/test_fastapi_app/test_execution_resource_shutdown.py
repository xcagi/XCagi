"""Shutdown invokes existing resource owners without initializing unused backends."""

from __future__ import annotations

import asyncio
import sys
from types import ModuleType

import pytest

from app.fastapi_app import resource_cleanup

BROWSER = "app.application.agent_orchestrator.browser_tool_process"
MCP = "app.infrastructure.mcp.persistent_sessions"
CONVERSATION = "app.domain.shared_services.conversation.manager"
MODEL = "app.infrastructure.llm.client"


def _install(monkeypatch, name, **functions):
    module = ModuleType(name)
    for key, value in functions.items():
        setattr(module, key, value)
    monkeypatch.setitem(sys.modules, name, module)


@pytest.mark.parametrize("failure", [None, "browser", "mcp", "conversation", "model"])
def test_shutdown_attempts_every_loaded_owner(monkeypatch, failure):
    called = []
    original = RuntimeError("close failed")

    def close(name):
        called.append(name)
        if failure == name:
            raise original

    async def conversation():
        close("conversation")

    _install(monkeypatch, BROWSER, close_all_browser_workers=lambda: close("browser"))
    _install(monkeypatch, MCP, close_all_sessions=lambda: close("mcp"))
    _install(monkeypatch, CONVERSATION, close_ai_conversation_service=conversation)
    _install(monkeypatch, MODEL, dispose_llm_client=lambda: close("model"))

    if failure is None:
        asyncio.run(resource_cleanup.close_execution_resources())
    else:
        with pytest.raises(RuntimeError) as caught:
            asyncio.run(resource_cleanup.close_execution_resources())
        assert caught.value is original
    assert called == ["browser", "mcp", "conversation", "model"]


def test_shutdown_does_not_import_unused_browser_or_mcp(monkeypatch):
    monkeypatch.delitem(sys.modules, BROWSER, raising=False)
    monkeypatch.delitem(sys.modules, MCP, raising=False)
    called = []

    async def close_model():
        called.append("model")

    monkeypatch.setattr(resource_cleanup, "close_llm_http_clients", close_model)
    asyncio.run(resource_cleanup.close_execution_resources())
    assert called == ["model"]
    assert BROWSER not in sys.modules
    assert MCP not in sys.modules
