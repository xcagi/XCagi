"""Streams must revalidate authentication before releasing each snapshot/event."""

import asyncio
import threading
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app.application.agent_orchestrator.run_events import RunEvent, events_after
from app.infrastructure.auth.agent_principal import AgentPrincipal
from app.infrastructure.auth.agent_stream import require_stream_authorizer


def test_disabled_session_user_cannot_obtain_agent_principal(monkeypatch):
    from app.infrastructure.auth.agent_principal import require_agent_principal

    user = SimpleNamespace(
        id="owner", username="owner", tenant_id="t", role="user", tier="", is_active=False
    )
    monkeypatch.setattr(
        "app.infrastructure.auth.agent_principal.resolve_session_user", lambda request: user
    )
    request = Request({"type": "http", "headers": []})
    with pytest.raises(HTTPException):
        require_agent_principal(request, x_user_id=None)


@pytest.mark.parametrize("change", ["expiry", "user", "tenant", "admin", "mod"])
def test_stream_authorizer_rechecks_original_identity(monkeypatch, change):
    original = AgentPrincipal(user_id="owner", tenant_id="t", mod_authorization={"mod_id": "a"})
    changed = {
        "expiry": HTTPException(status_code=401),
        "user": replace(original, user_id="other"),
        "tenant": replace(original, tenant_id="other"),
        "admin": replace(original, is_admin=True),
        "mod": replace(original, mod_authorization={"mod_id": "b"}),
    }[change]
    resolver = Mock(side_effect=[original, changed])
    monkeypatch.setattr("app.infrastructure.auth.agent_stream.require_agent_principal", resolver)
    request = Request({"type": "http", "headers": []})
    check = require_stream_authorizer(request, original)
    assert asyncio.run(check()) is True
    assert asyncio.run(check()) is False
    assert resolver.call_count == 2


@pytest.mark.parametrize("kind", ["tasks", "events"])
@pytest.mark.parametrize("valid_before_read", [False, True])
def test_stream_drops_data_when_authorization_expires(monkeypatch, kind, valid_before_read):
    from app.application.agent_orchestrator import InMemoryAgentRunRepository
    from app.application.agent_orchestrator.task_execution_repository import (
        InMemoryTaskExecutionRepository,
    )
    from app.fastapi_routes.domains.agent import event_routes, task_routes

    principal = AgentPrincipal(user_id="owner")
    authorize = AsyncMock(side_effect=[True, False] if valid_before_read else [False])
    if kind == "tasks":
        repository = InMemoryAgentRunRepository()
        queue = InMemoryTaskExecutionRepository()
        fetch = Mock(return_value=[])
        monkeypatch.setattr(task_routes, "scoped_tasks", fetch)
        monkeypatch.setattr(task_routes, "_execution_map", lambda tasks, *, queue=None: {})
        monkeypatch.setattr(task_routes, "get_agent_run_repository", lambda: repository)
        monkeypatch.setattr(task_routes, "get_task_execution_repository", lambda: queue)
        monkeypatch.setattr(task_routes, "AgentOrchestrator", lambda *, repository: object())
        response = asyncio.run(
            task_routes.stream_agent_tasks(once=True, principal=principal, authorize=authorize)
        )
    else:
        fetch = Mock(wraps=events_after)
        run = SimpleNamespace(events=[RunEvent("run", "secret")], status="running")
        monkeypatch.setattr(event_routes, "events_after", fetch)
        monkeypatch.setattr(event_routes, "_owned_run", lambda *args: (run, None))
        monkeypatch.setattr(event_routes, "AgentOrchestrator", object)
        response = asyncio.run(
            event_routes.stream_agent_run_events(
                "run", after_event_id=None, principal=principal, authorize=authorize
            )
        )

    async def consume():
        return [chunk async for chunk in response.body_iterator]

    assert asyncio.run(consume()) == ["event: stream.closed\ndata: {}\n\n"]
    assert fetch.call_count == int(valid_before_read)


@pytest.mark.parametrize(
    "status", ["succeeded", "timed_out", "rejected", "completed", "failed", "cancelled"]
)
async def test_terminal_stream_drains_final_event_before_closing(monkeypatch, status):
    from app.fastapi_routes.domains.agent import event_routes

    loop_thread = threading.get_ident()
    owners = []
    run = SimpleNamespace(
        status=status, events=[RunEvent("run", "run.observed", event_id="last")]
    )

    def owned(*args):
        owners.append(threading.get_ident())
        return run, None

    reads = Mock(wraps=events_after)
    monkeypatch.setattr(event_routes, "events_after", reads)
    monkeypatch.setattr(event_routes, "AgentOrchestrator", object)
    monkeypatch.setattr(event_routes, "_owned_run", owned)
    monkeypatch.setattr(event_routes, "_public_event_dict", lambda event: {"status": status})
    monkeypatch.setattr(event_routes.asyncio, "sleep", AsyncMock())
    response = await event_routes.stream_agent_run_events(
        "run",
        after_event_id=None,
        principal=AgentPrincipal(user_id="owner"),
        authorize=AsyncMock(return_value=True),
    )
    chunks = [chunk async for chunk in response.body_iterator]
    assert len(chunks) == 2 and "id: last" in chunks[0] and "stream.closed" in chunks[1]
    assert [call.args[2] for call in reads.call_args_list] == [None, "last"]
    assert len(owners) == 3  # preflight and one read per poll, including final drain
    assert loop_thread not in owners


@pytest.mark.parametrize("kind", ["tasks", "events"])
async def test_idle_stream_keeps_connection_without_fabricating_progress(monkeypatch, kind):
    from app.fastapi_routes.domains.agent import event_routes, task_routes

    principal = AgentPrincipal(user_id="owner")
    if kind == "tasks":
        monkeypatch.setattr(task_routes, "_STREAM_HEARTBEAT_SECONDS", 0)
        monkeypatch.setattr(task_routes, "_STREAM_INTERVAL_SECONDS", 0)
        monkeypatch.setattr(task_routes, "get_agent_run_repository", object)
        monkeypatch.setattr(task_routes, "_task_view_key", lambda *args: ("repo", "db", "user"))
        monkeypatch.setattr(task_routes, "_cached_task_snapshot", lambda *args: "[]")
        response = await task_routes.stream_agent_tasks(
            once=False,
            principal=principal,
            authorize=AsyncMock(side_effect=[True, True, True, False]),
        )
    else:
        monkeypatch.setattr(event_routes, "_STREAM_HEARTBEAT_SECONDS", 0)
        monkeypatch.setattr(event_routes, "AgentOrchestrator", object)
        run = SimpleNamespace(status="running", events=[])
        monkeypatch.setattr(event_routes, "_owned_run", lambda *args: (run, None))
        response = await event_routes.stream_agent_run_events(
            "run",
            after_event_id=None,
            principal=principal,
            authorize=AsyncMock(side_effect=[True, False]),
        )
    chunks = [chunk async for chunk in response.body_iterator]
    expected = ["event: task.snapshot\ndata: []\n\n"] if kind == "tasks" else []
    assert chunks == [*expected, ": keep-alive\n\n", "event: stream.closed\ndata: {}\n\n"]
