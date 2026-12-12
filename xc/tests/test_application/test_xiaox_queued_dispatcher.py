"""Host-side autonomous dispatch regression; external model I/O is synthetic."""

from __future__ import annotations

import time

import httpx

from app.application.agent_orchestrator.task_dispatcher import (
    AgentTaskDispatcher,
    set_agent_task_dispatcher_for_tests,
)
from app.application.super_employee.para import ParaClient
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.fixtures.xiaox_http_runtime import runtime_entry as runtime_entry


def test_dispatcher_claims_persisted_local_task_without_para(runtime_entry, monkeypatch):
    """The real host polling loop must not need an available Para transport."""
    state = runtime_entry
    para_attempts = []

    def offline(*args, **kwargs):
        para_attempts.append("transport")
        raise httpx.ConnectError("isolated Para transport is offline")

    monkeypatch.setattr(ParaClient, "para_api_url", lambda self: "http://127.0.0.1:1")
    monkeypatch.setattr(ParaClient, "para_token", offline)
    monkeypatch.setattr(ParaClient, "para_request", offline)
    dispatcher = AgentTaskDispatcher(
        execution_repository=state.queue,
        run_repository=state.repository,
        max_workers=1,
        poll_seconds=0.1,
        lease_seconds=120,
    )
    set_agent_task_dispatcher_for_tests(dispatcher)
    payload = {"message": "解释库存含义", "request_id": "local-with-para-offline"}
    admitted = state.client.post("/api/agent/runs", json=payload)
    assert admitted.status_code == 202, admitted.text
    run_id = admitted.json()["data"]["run_id"]
    original = state.repository.get(run_id)
    task_id = original.metadata["task_context"]["task_id"]
    assert state.queue.get(run_id).execution_count == 0
    assert state.calls == []

    # No manual claim or drain: the coordinator reads the persisted row.
    dispatcher.start()
    try:
        deadline = time.monotonic() + state.settings.turn_timeout_seconds + 15
        while time.monotonic() < deadline:
            execution = state.queue.get(run_id)
            if execution.state in {"succeeded", "failed", "unknown", "cancelled"}:
                break
            time.sleep(0.1)
        assert state.queue.get(run_id).state == "succeeded"
        saved = state.repository.get(run_id)
        assert saved.status == "completed"
        assert saved.metadata["task_context"]["task_id"] == task_id
        assert saved.user_id == original.user_id
        assert state.queue.get(run_id).execution_count == 1
        assert len(state.calls) == 1
        assert state.calls[0]["run_id"] == run_id
        assert para_attempts == []
    finally:
        dispatcher.stop(timeout=15)


def test_restart_after_queue_write_outage_reuses_returned_xiaox_receipt(runtime_entry, monkeypatch):
    state = runtime_entry
    admitted = state.client.post(
        "/api/agent/runs", json={"message": "解释库存含义", "request_id": "settlement-outage"}
    )
    assert admitted.status_code == 202, admitted.text
    run_id = admitted.json()["data"]["run_id"]
    claim = state.queue.claim("first", lease_seconds=120, run_id=run_id)
    first = AgentTaskDispatcher(execution_repository=state.queue, run_repository=state.repository)

    def offline(*args, **kwargs):
        raise TimeoutError("queue write unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(state.queue, "finish", offline)
        first._execute_claim(claim, "first")
    assert state.repository.get(run_id).status == "completed"
    assert state.queue.get(run_id).state == "running"
    assert len(state.calls) == 1

    restarted = AgentTaskDispatcher(execution_repository=state.queue, run_repository=state.repository)
    recovered = state.queue.claim(
        "second", lease_seconds=120, run_id=run_id, now=claim.lease_expires_at
    )
    assert recovered.recovery_count == 1
    restarted._execute_claim(recovered, "second")
    assert state.queue.get(run_id).state == "succeeded"
    assert state.repository.get(run_id).status == "completed"
    assert len(state.calls) == 1
