"""Management dispatch through the workspace, original SQL task and employee worker."""

from __future__ import annotations

import json
import pytest

from app.db.models.user import Session as UserSession
from app.fastapi_routes.domains.agent.route_support import request_runtime_context
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.fixtures.xiaox_http_runtime import (
    dynamic_chat_runtime as dynamic_chat_runtime,
    fixture_goal_review,
    runtime_entry as runtime_entry,
)


def _request():
    task = "列出员工可读取的项目文档"
    return {
        "task_id": "dispatch-site-docs",
        "tool_id": "employee",
        "action": "execute",
        "params": {"employee_id": "site-content-editor", "task": task,
                   "input": {"management_skill_id": "seo-sitemap-curator", "handler": "specialized", "tool": "list_docs"}},
        "runtime_context": {"source": "admin_employee_workspace"},
    }


def _platform_account(state):
    with state.actor.factory.begin() as db:
        session = db.get(UserSession, state.actor.session_row_id)
        session.account_kind, session.market_is_admin = "admin", True
        session.user.tier, session.user.tenant_id = "admin", None
    return request_runtime_context(state.actor.request)


def test_an_ordinary_account_cannot_enqueue_management_work(runtime_entry, trusted_actor):
    actor = trusted_actor(role="user", tier="enterprise")
    body = _request()
    body["runtime_context"].update(role="admin", tenant_id=None, _actor_authorization={"role":"admin"})
    denied = runtime_entry.client.post("/api/agent/tasks", json=body, headers=actor.headers)
    assert denied.status_code == 403, denied.text
    assert runtime_entry.repository.list_recent() == []


def test_workspace_skill_tracks_original_dispatch_and_actual_employee_output(dynamic_chat_runtime, monkeypatch):
    from app.application.agent_orchestrator.approval_grant import issue_approval_grant
    from app.application.agent_orchestrator.approval_transaction import approve_and_enqueue

    state = dynamic_chat_runtime
    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "personal")
    context = _platform_account(state)
    body = _request()
    params = body["params"]
    state.actions = [{"tool_id":"employee", "action":"execute","call_id":"site-docs","params":params}]
    errors = []
    def observe(binding):
        original = state.bridge.invoke
        def observed(*args, **kwargs):
            try:
                return original(*args, **kwargs)
            except Exception as exc:
                errors.append((args[1], str(exc)))
                raise
        state.bridge.invoke = observed
    state.on_turn = observe
    state.review = lambda prompt: fixture_goal_review(prompt, kind="read")
    api = "/api/agent/tasks"
    response = state.client.post(api, json=body)
    assert response.status_code == 202, response.text
    parent_id = response.json()["data"]["run_id"]
    parent = state.repository.get(parent_id)
    assert parent.intent == "xiaox.runtime" and parent.metadata["management_dispatch_sha256"]
    assert state.queue.get(parent_id).state == "queued"
    replay = state.client.post(api, json=body)
    assert replay.json()["data"]["run_id"] == parent_id and replay.json()["deduplicated"]
    changed = {**body, "params": {**params, "task": "新的任务"}}
    assert state.client.post(api, json=changed).status_code == 409
    state.drain(parent_id)
    assert state.receipts, str(errors) + json.dumps(state.repository.get(parent_id).final_output, ensure_ascii=False)
    pending = state.receipts[0]
    assert pending.get("pending_approval"), pending
    child = state.repository.get(pending["run_id"])
    assert child.metadata["runtime_context"]["parent_run_id"] == parent_id
    token = issue_approval_grant(child, principal_id=context["user_id"])["grant"]
    approve_and_enqueue(state.repository, state.queue, run_id=child.run_id, token=token,
                        principal_id=context["user_id"],runtime_context=context,
                        authenticated_actor_binding=context["_actor_authorization"])
    observed = state.drain(child.run_id)
    output = observed.tool_calls[0].output
    assert "seo-sitemap-curator" in json.dumps(output, ensure_ascii=False), output
    assert ".md" in json.dumps(output, ensure_ascii=False), output
