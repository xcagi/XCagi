"""Application-wide execution resource shutdown."""

from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import Callable

from app.utils.operational_errors import BOUNDARY_ERRORS

logger = logging.getLogger(__name__)


async def close_llm_http_clients() -> None:
    """Release every process-wide LLM/planner HTTP connection."""
    from app.domain.shared_services.conversation.manager import close_ai_conversation_service
    from app.infrastructure.llm.client import dispose_llm_client

    try:
        await close_ai_conversation_service()
    finally:
        dispose_llm_client()


async def _close_loaded(module_name: str, closer_name: str) -> None:
    """Do not initialize an unused tool backend just to shut it down."""
    module = sys.modules.get(module_name)
    if module is not None:
        await asyncio.to_thread(getattr(module, closer_name))


async def close_execution_resources() -> None:
    """Drain existing resource owners after application producers have stopped.

    Browser workers own their subprocess trees; the MCP registry owns SDK
    sessions. Neither this boundary nor shutdown creates another resource ledger.
    Attempt every owner even if an earlier close raises.
    """
    first_error: Exception | None = None
    closers: tuple[tuple[str, Callable], ...] = (
        (
            "browser workers",
            lambda: _close_loaded(
                "app.application.agent_orchestrator.browser_tool_process",
                "close_all_browser_workers",
            ),
        ),
        (
            "MCP sessions",
            lambda: _close_loaded(
                "app.infrastructure.mcp.persistent_sessions",
                "close_all_sessions",
            ),
        ),
        ("model clients", close_llm_http_clients),
    )
    for name, close in closers:
        try:
            await close()
        except BOUNDARY_ERRORS as exc:
            logger.error("Execution resource shutdown failed for %s (%s)", name, type(exc).__name__)
            if first_error is None:
                first_error = exc
    if first_error is not None:
        raise first_error
