"""现行 ai_intent HTTP 路由的聊天与意图识别回归。"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.fastapi_routes import ai_intent
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


@pytest.fixture
def app_with_routers() -> FastAPI:
    app = FastAPI()
    app.include_router(ai_intent.router)
    return app


@pytest.fixture
def client(app_with_routers: FastAPI) -> TestClient:
    with TestClient(app_with_routers) as c:
        yield c


# ---------------------------------------------------------------------------
# GET /api/ai/test
# ---------------------------------------------------------------------------


def test_ai_test_endpoint(client: TestClient) -> None:
    r = client.get("/api/ai/test")
    assert r.status_code == 200
    body = r.json()
    assert body["success"] is True
    assert "message" in body
    assert "timestamp" in body


# ---------------------------------------------------------------------------
# POST /api/ai/intent/test
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_recognize_intents(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    fake = MagicMock(
        return_value={
            "primary_intent": "shipment_generate",
            "tool_key": "shipment_generate",
            "is_greeting": False,
            "intent_hints": ["生成发货单"],
        }
    )
    monkeypatch.setattr("app.domain.app_pure.ai_chat_helpers.recognize_intents", fake)
    return fake


def test_intent_test_success(client: TestClient, mock_recognize_intents: MagicMock) -> None:
    r = client.post("/api/ai/intent/test", json={"message": "生成发货单"})
    assert r.status_code == 200
    body = r.json()
    assert body["success"] is True
    assert body["data"]["primary_intent"] == "shipment_generate"
    assert body["data"]["tool_key"] == "shipment_generate"


def test_rule_preview_receipt_uses_the_request_owner(client, trusted_actor, monkeypatch):
    from app.application.agent_orchestrator import chat_trace
    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
    from app.application.agent_orchestrator.task_models import tenant_id_of_run
    from app.db.models.user import Session as UserSession

    actor = trusted_actor()
    repo = SQLAlchemyAgentRunRepository(session_factory=actor.factory)
    monkeypatch.setattr(chat_trace, "get_agent_run_repository", lambda: repo)
    body = {"message": "查询库存", "user_id": "another-user", "tenant_id": "another-tenant"}
    signed = client.post("/api/ai/intent/test", headers=actor.headers, json=body)
    assert signed.status_code == 200 and signed.json()["data"]["primary_intent"] == "materials"
    run = repo.get(signed.json()["run_id"])
    assert (run.user_id, tenant_id_of_run(run)) == (str(actor.user_id), str(actor.tenant_id))
    anonymous = client.post("/api/ai/intent/test", json=body)
    assert anonymous.status_code == 200 and anonymous.json()["data"] == signed.json()["data"]
    run = repo.get(anonymous.json()["run_id"])
    assert run.user_id == "ai-intent-route" and not tenant_id_of_run(run)
    with actor.factory.begin() as db:
        db.delete(db.get(UserSession, actor.session_row_id))
    revoked = client.post("/api/ai/intent/test", headers=actor.headers, json=body)
    assert revoked.status_code == 401
    assert len(repo.list_recent(limit=10)) == 2


def test_intent_test_empty_message(client: TestClient) -> None:
    r = client.post("/api/ai/intent/test", json={"message": ""})
    assert r.status_code == 400
    body = r.json()
    assert body["success"] is False
    assert "消息内容不能为空" in body["message"]


def test_intent_test_missing_message(client: TestClient) -> None:
    r = client.post("/api/ai/intent/test", json={})
    assert r.status_code == 400
    assert r.json()["success"] is False


def test_intent_test_recognizer_raises(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.domain.app_pure.ai_chat_helpers.recognize_intents",
        MagicMock(side_effect=OSError("意图规则读取失败")),
    )
    r = client.post("/api/ai/intent/test", json={"message": "测试"})
    assert r.status_code == 500
    body = r.json()
    assert body["success"] is False
    assert "意图识别失败" in body["message"]


# ---------------------------------------------------------------------------
# POST /api/ai/chat-unified
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_chat_single(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    fake = MagicMock(
        return_value={
            "success": True,
            "message": "处理完成",
            "data": {"text": "测试回复", "action": "ai_response", "data": {}},
            "response": "测试回复",
        }
    )
    monkeypatch.setattr("app.domain.app_pure.ai_chat_helpers.unified_chat_single_payload", fake)
    return fake


def test_chat_unified_success(client: TestClient, mock_chat_single: MagicMock) -> None:
    r = client.post("/api/ai/chat-unified", json={"message": "你好"})
    assert r.status_code == 200
    body = r.json()
    assert body["success"] is True
    assert body["data"]["text"] == "测试回复"


def test_chat_unified_passes_user_id_and_source(
    client: TestClient, mock_chat_single: MagicMock
) -> None:
    r = client.post(
        "/api/ai/chat-unified",
        json={"message": "你好", "user_id": "u123", "source": "PRO"},
    )
    assert r.status_code == 200
    args = mock_chat_single.call_args.args
    assert args[0] == "你好"
    assert args[1] == "u123"
    assert args[3] == "pro"


def test_chat_unified_empty_message(client: TestClient) -> None:
    r = client.post("/api/ai/chat-unified", json={"message": ""})
    assert r.status_code == 400
    body = r.json()
    assert body["success"] is False
    assert "消息内容不能为空" in body["message"]


def test_chat_unified_missing_message(client: TestClient) -> None:
    r = client.post("/api/ai/chat-unified", json={})
    assert r.status_code == 400
    assert r.json()["success"] is False


def test_chat_unified_respects_explicit_http_status(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "app.domain.app_pure.ai_chat_helpers.unified_chat_single_payload",
        MagicMock(
            return_value={
                "success": False,
                "message": "AI 服务错误",
                "_http_status": 500,
            }
        ),
    )
    r = client.post("/api/ai/chat-unified", json={"message": "测试"})
    assert r.status_code == 500
    assert r.json()["success"] is False


def test_chat_unified_get_is_not_allowed(client: TestClient) -> None:
    r = client.get("/api/ai/chat-unified")
    assert r.status_code in (404, 405)


# ---------------------------------------------------------------------------
# POST /api/ai/chat-unified/batch
# ---------------------------------------------------------------------------


def test_chat_unified_batch_empty(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.domain.app_pure.ai_chat_helpers.normalize_batch_messages_payload",
        MagicMock(return_value=[]),
    )
    r = client.post("/api/ai/chat-unified/batch", json={"messages": []})
    assert r.status_code == 400
    assert r.json()["success"] is False


def test_chat_unified_batch_too_many(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.domain.app_pure.ai_chat_helpers.normalize_batch_messages_payload",
        MagicMock(return_value=[f"m{i}" for i in range(25)]),
    )
    r = client.post("/api/ai/chat-unified/batch", json={"messages": ["x"] * 25})
    assert r.status_code == 400
    assert "最多 20 条" in r.json()["message"]


def test_chat_unified_batch_success(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.domain.app_pure.ai_chat_helpers.normalize_batch_messages_payload",
        MagicMock(return_value=["a", "b", "c"]),
    )
    monkeypatch.setattr(
        "app.domain.app_pure.ai_chat_helpers.unified_chat_single_payload",
        MagicMock(
            side_effect=lambda *a, **kw: {
                "success": True,
                "data": {"text": f"reply-{a[0]}"},
            }
        ),
    )
    r = client.post("/api/ai/chat-unified/batch", json={"messages": ["a", "b", "c"]})
    assert r.status_code == 200
    body = r.json()
    assert body["success"] is True
    assert body["batch"] is True
    assert body["count"] == 3
    assert [item["data"]["text"] for item in body["results"]] == [
        "reply-a",
        "reply-b",
        "reply-c",
    ]


# ---------------------------------------------------------------------------
# Response format
# ---------------------------------------------------------------------------


def test_ai_test_response_is_json(client: TestClient) -> None:
    r = client.get("/api/ai/test")
    assert "application/json" in r.headers.get("content-type", "")
    body = r.json()
    assert isinstance(body, dict)
    assert "success" in body


def test_chat_unified_batch_preserves_child_identity_and_failure_status(client, monkeypatch):
    captured = []

    def execute(message, user_id, remote_addr, source, mode, context, *, request):
        captured.append((message, context["turn_id"], context["task_id"]))
        if message == "second":
            return {
                "success": False,
                "_http_status": 503,
                "execution": {"committed": False, "outcome": "not_executed", "effect": "none"},
            }
        return {"success": True, "response": "first", "run_id": "first-run"}

    monkeypatch.setattr(
        "app.domain.app_pure.ai_chat_helpers.unified_chat_single_payload", execute
    )
    monkeypatch.setattr(ai_intent, "_attach_unified_chat_run", lambda payload, **kwargs: payload)
    response = client.post(
        "/api/ai/chat-unified/batch",
        json={
            "messages": ["first", "second"],
            "context": {"turn_id": "original-turn", "task_id": "original-task"},
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["success"] is False and body["count"] == 2
    assert body["results"][0]["run_id"] == "first-run"
    assert body["results"][1]["_http_status"] == 503
    assert body["results"][1]["execution_state"] == "not_executed"
    assert captured == [
        ("first", "original-turn:1", "original-task:1"),
        ("second", "original-turn:2", "original-task:2"),
    ]


def test_historical_chat_routes_are_marked_deprecated(app_with_routers):
    paths = app_with_routers.openapi()["paths"]
    for path in ("/api/ai/chat-unified", "/api/ai/chat-unified/batch"):
        assert paths[path]["post"]["deprecated"] is True

