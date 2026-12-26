"""Legacy conversation contracts exercised against the single active runtime.

These tests keep the historical discovery path while using the authenticated
Responses gateway and SQL receipts. They do not resurrect ApiMixin or its loop.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from app.application.agent_runtime.chat import runtime_chat_payload
from app.infrastructure.billing import model_usage as ledger
from app.infrastructure.xiaox.model_gateway import MODEL_PATH
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.test_application.test_xiaox_model_gateway import gateway as gateway
from tests.test_application.test_xiaox_model_gateway import post


@pytest.mark.parametrize("requested, expected", [(None, 1024), (512, 512), (2000, None)])
def test_conversation_output_budget_uses_qualified_route(gateway, requested, expected):
    client, store, calls, _, app = gateway
    route = replace(app.state.xiaox_model_route, max_output_tokens=1024)
    app.state.xiaox_model_route = route
    store.binding.metadata["runtime_config"] = route.runtime_identity()
    result = post(client, **({"max_output_tokens": requested} if requested is not None else {}))
    if expected is None:
        assert result.status_code == 400
        assert calls == [] and not store.binding.metadata.get("model_requests")
        assert ledger.get_model_wallet("71")["balance_units"] == 100
    else:
        assert result.status_code == 200 and len(calls) == 1
        submitted = json.loads(calls[0].content)
        assert submitted["model"] == route.model
        assert submitted["max_output_tokens"] == expected
        assert store.run.llm_calls[0].provider_id == route.provider_id


@pytest.mark.parametrize("field", ["input", "instructions", "tools", "text"])
def test_oversized_context_is_rejected_before_provider_or_billing(gateway, field):
    client, store, calls, _, _ = gateway
    content = "1" * 128000
    value = {
        "input": content,
        "instructions": content,
        "tools": [
            {"type": "function", "name": "mcp__xcmax__capability_search", "description": content}
        ],
        "text": {
            "format": {
                "type": "json_schema",
                "name": "reply",
                "schema": {"type": "object", "description": content},
            }
        },
    }[field]
    result = post(client, max_output_tokens=30, **{field: value})
    assert result.status_code == 400
    assert "context" in result.json()["detail"].lower()
    assert calls == [] and not store.binding.metadata.get("model_requests")
    assert ledger.get_model_wallet("71")["balance_units"] == 100


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "window, output, status", [(16384, 1024, 400), (32000, 1024, 200), (32000, 20000, 400)]
)
def test_same_input_uses_selected_capacity_and_actual_output_reserve(
    gateway, stream, window, output, status
):
    client, store, calls, reply, app = gateway
    route = replace(app.state.xiaox_model_route, context_window=window, max_output_tokens=output)
    app.state.xiaox_model_route = route
    store.binding.metadata["runtime_config"] = route.runtime_identity()
    original = "1" * 80000

    def respond(request):
        calls.append(json.loads(request.content))
        if stream:
            event = json.dumps({"type": "response.completed", "response": reply})
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"}, content=f"data: {event}\n\n"
            )
        return httpx.Response(200, json=reply)

    app.state.xiaox_http_client_factory = lambda **kwargs: httpx.AsyncClient(
        transport=httpx.MockTransport(respond), **kwargs
    )
    result = post(client, input=original, stream=stream, max_output_tokens=output)
    assert result.status_code == status
    if status == 200:
        assert len(calls) == 1
        assert calls[0]["input"] == original and calls[0]["max_output_tokens"] == output
        assert ledger.get_model_wallet("71")["balance_units"] == 98
    else:
        assert calls == [] and not store.binding.metadata.get("model_requests")
        assert ledger.get_model_wallet("71")["balance_units"] == 100


@pytest.fixture
def opaque_image_url():
    import base64
    import io
    import random

    from PIL import Image

    pixels = random.Random(71).randbytes(224 * 224 * 3)
    with Image.frombytes("RGB", (224, 224), pixels) as picture, io.BytesIO() as buffer:
        picture.save(buffer, format="PNG")
        encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    assert len(encoded) >= 150_000
    return "data:image/png;base64," + encoded


def test_image_without_optional_capability_policy_forwards_directly(gateway, opaque_image_url):
    client, _, calls, _, app = gateway
    assert not hasattr(app.state, "xiaox_require_model_capabilities")
    image = {"type": "input_image", "image_url": opaque_image_url}
    history = [{"type": "message", "role": "user", "content": [image]}]
    assert post(client, input=history).status_code == 200
    assert len(calls) == 1 and json.loads(calls[0].content)["input"] == history


def qualify_conversation_vision(gateway, directory, **body):
    from tests.fixtures.xiaox_http_runtime import qualify_gateway_route

    client, store, calls, _, app = gateway
    qualify_gateway_route(app, app.state.xiaox_model_route, directory, vision=False)
    denied = post(client, **body)
    assert denied.status_code == 422
    reason = denied.json()["detail"]
    assert reason["code"] == "model_capability_unverified" and reason["required"] == ["vision"]
    assert calls == [] and not store.binding.metadata.get("model_requests")
    assert ledger.get_model_wallet("71")["balance_units"] == 100
    # This transport fixture answers an actual randomized image challenge for the selected route.
    qualify_gateway_route(app, app.state.xiaox_model_route, directory, vision=True)


@pytest.mark.parametrize(
    "kind, field",
    [
        ("reasoning", "encrypted_content"),
        ("compaction", "encrypted_content"),
        ("input_image", "image_url"),
        ("input_file", "file_data"),
    ],
)
@pytest.mark.parametrize("large_text", [False, True])
def test_opaque_input_is_preserved_without_hiding_oversized_text(
    gateway, tmp_path, opaque_image_url, kind, field, large_text
):
    client, store, calls, _, _ = gateway
    opaque = {"type": kind, field: opaque_image_url if kind == "input_image" else "a" * 150000}
    history = (
        [opaque]
        if kind in {"reasoning", "compaction"}
        else [{"type": "message", "role": "user", "content": [opaque]}]
    )
    history.append({"role": "user", "content": "1" * (128000 if large_text else 10)})
    if kind == "input_image" and not large_text:
        qualify_conversation_vision(gateway, tmp_path, input=history)
    result = post(client, input=history)
    if large_text:
        assert result.status_code == 400 and calls == []
        assert not store.binding.metadata.get("model_requests")
        assert ledger.get_model_wallet("71")["balance_units"] == 100
    else:
        assert result.status_code == 200 and len(calls) == 1
        assert json.loads(calls[0].content)["input"] == history


@pytest.mark.parametrize("kind", [["compaction"], {"type": "compaction"}])
def test_malformed_type_cannot_exempt_large_input_from_text_budget(gateway, kind):
    client, store, calls, _, _ = gateway
    result = post(client, input=[{"type": kind, "encrypted_content": "1" * 128000}])
    assert result.status_code == 400 and "context" in result.json()["detail"].lower()
    assert calls == [] and not store.binding.metadata.get("model_requests")
    assert ledger.get_model_wallet("71")["balance_units"] == 100


@pytest.mark.parametrize("with_media", [False, True])
@pytest.mark.parametrize("large_text", [False, True])
def test_prompt_variables_respect_text_budget_and_preserve_original_payload(
    gateway, tmp_path, opaque_image_url, with_media, large_text
):
    client, store, calls, _, _ = gateway
    variables = {"question": "1" * (128000 if large_text else 10)}
    if with_media:
        variables.update(
            image={"type": "input_image", "image_url": opaque_image_url},
            file={"type": "input_file", "file_data": "a" * 150000, "filename": "input.pdf"},
        )
    prompt = {"id": "pmpt-audit", "variables": variables}
    if with_media and not large_text:
        qualify_conversation_vision(gateway, tmp_path, prompt=prompt)
    result = post(client, prompt=prompt)
    if large_text:
        assert result.status_code == 400 and "context" in result.json()["detail"].lower()
        assert calls == [] and not store.binding.metadata.get("model_requests")
        assert ledger.get_model_wallet("71")["balance_units"] == 100
    else:
        assert result.status_code == 200 and len(calls) == 1
        assert json.loads(calls[0].content)["prompt"] == prompt


def test_authorized_fallback_preserves_text_budget_and_original_input(gateway, monkeypatch):
    from app.infrastructure.xiaox import model_gateway
    from tests.test_application.test_xiaox_model_gateway_settlement import authorize_backup

    client, store, calls, reply, app = gateway
    primary, backup = authorize_backup(app, store)

    async def no_wait(*args):
        return True

    monkeypatch.setattr(model_gateway, "_wait_for_model_retry", no_wait)

    def limited(request):
        body = json.loads(request.content)
        calls.append(body)
        return (
            httpx.Response(429)
            if body["model"] == primary.model
            else httpx.Response(200, json={**reply, "model": backup.model})
        )

    app.state.xiaox_http_client_factory = lambda **kwargs: httpx.AsyncClient(
        transport=httpx.MockTransport(limited), **kwargs
    )
    result = post(client, input="1" * 80000)
    assert result.status_code == 200
    assert [item["model"] for item in calls] == [primary.model, backup.model]
    assert all(item["input"] == "1" * 80000 for item in calls)
    assert all(item["max_output_tokens"] == primary.max_output_tokens for item in calls)
    requests = list(store.binding.metadata["model_requests"].values())
    assert [item["state"] for item in requests] == ["failed", "completed"]
    assert len({item["request_group"] for item in requests}) == 1
    assert store.run.metadata["runtime_effective_model_route"] == backup.identity
    assert ledger.get_model_wallet("71")["balance_units"] == 98


@pytest.mark.parametrize("stream", [False, True])
def test_model_usage_is_queryable_after_sql_reopen(gateway, trusted_actor, stream):
    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
    from app.infrastructure.xiaox.binding import XiaoxBindingStore
    from app.mod_sdk.employee_specialized_tools import TOOL_REGISTRY
    from tests.test_application.test_xiaox_binding import make_binding

    client, _, calls, _, app = gateway
    actor = trusted_actor(user_id=71)
    route = app.state.xiaox_model_route
    store, run, grant = make_binding(actor, runtime_config=route.runtime_identity())
    app.state.xiaox_binding_store = store
    app.state.xiaox_run_id = run.run_id
    before = store.get(run.run_id)
    original_calls = [call.to_dict() for call in before.run.llm_calls]
    original_ids = {call["call_id"] for call in original_calls}
    assert len(original_calls) == len(original_ids) == 2
    assert all(call_id.startswith("fixture_inventory_") for call_id in original_ids)
    original_requests = set(before.metadata.get("model_requests") or {})
    assert ledger.list_model_usage_entries(run_id=run.run_id, user_id="71") == []
    response = client.post(
        MODEL_PATH,
        headers={"authorization": f"Bearer {grant.model_token}"},
        json={"model": route.model, "input": "test", "stream": stream},
    )
    assert response.status_code == 200 and len(calls) == 1
    reopened = XiaoxBindingStore(SQLAlchemyAgentRunRepository(session_factory=actor.factory))
    saved = reopened.get(run.run_id)
    assert [call.to_dict() for call in saved.run.llm_calls if call.call_id in original_ids] == (
        original_calls
    )
    assert len(saved.run.llm_calls) == len(original_calls) + 1
    (receipt,) = [call for call in saved.run.llm_calls if call.call_id not in original_ids]
    requests = saved.metadata["model_requests"]
    assert set(requests) - original_requests == {receipt.call_id}
    assert requests[receipt.call_id]["state"] == "completed"
    (entry,) = ledger.list_model_usage_entries(run_id=run.run_id, user_id="71")
    assert entry["usage_key"] == receipt.metadata["usage_key"]
    assert entry["usage_key"] == requests[receipt.call_id]["usage_key"]
    assert receipt.cost_units == entry["cost_units"] == 2
    assert (receipt.provider_id, receipt.model) == (route.provider_id, route.model)
    assert (receipt.prompt_tokens, receipt.completion_tokens, receipt.total_tokens) == (
        1500,
        500,
        2000,
    )
    summary = asyncio.run(
        TOOL_REGISTRY["query_local_token_usage"](
            {"user_id": "71", "run_id": run.run_id}, actor.context
        )
    )
    assert summary["ok"] is True
    assert summary["usage_summary"] == {
        "total_calls": 1,
        "prompt_tokens": 1500,
        "completion_tokens": 500,
        "total_tokens": 2000,
        "cost_units": 2,
    }
    assert summary["groups"][route.model]["total_tokens"] == 2000
    assert ledger.get_model_wallet("71")["balance_units"] == 98


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["completed", "waiting_user", "waiting_approval", "blocked"])
async def test_compatibility_chat_keeps_canonical_response_fields(monkeypatch, state):
    from app.domain.shared_services.conversation.manager import AIConversationService

    original = runtime_chat_payload(
        {
            "ok": state == "completed",
            "execution_state": state,
            "run_id": "original-run",
            "output": "请提供客户名称" if state == "waiting_user" else "本轮真实答复",
            "needs_user_input": state == "waiting_user",
            "pending_approval": state == "waiting_approval",
            "clarification": {"question": "请提供客户名称", "missing_slots": ["customer_name"]},
            "business_receipts": [{"id": "receipt-1", "status": state}],
        },
        conversation_id="original-conversation",
    )
    app = SimpleNamespace(process_chat=Mock(return_value=original))
    monkeypatch.setattr("app.application.get_ai_chat_app_service", lambda: app)
    service = AIConversationService.__new__(AIConversationService)
    context = {"conversation_id": "original-conversation", "file_context": {"name": "input.csv"}}
    result = await service.chat("owner", "当前请求", context, "web")
    app.process_chat.assert_called_once_with(
        "owner", "当前请求", context, "web", {"name": "input.csv"}
    )
    assert result["text"] == original["response"] == result["message"]
    assert result["action"] == original["data"]["action"]
    assert result["data"] == original["data"]
    assert result["success"] is (state == "completed")
    assert result["needs_user_input"] is (state == "waiting_user")
    assert result["requires_confirmation"] is (state == "waiting_approval")
    assert result["execution_state"] == state and result["run_id"] == "original-run"
