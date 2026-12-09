"""Real mobile SSE admission/SQL recovery must execute a failed-save turn once."""

import errno
import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.application.ai_chat import dialogue_memory as memory
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


@pytest.mark.parametrize("sql_saved", [True, False])
def test_mobile_sse_settlement_failure_replays_without_executing_again(
    trusted_actor, monkeypatch, tmp_path, sql_saved
):
    from app.db.models import AIConversation
    from app.db.models.user import Session
    from app.domain.shared_services import conversation_service
    from app.fastapi_routes.mobile_extensions.routes_employee_chat import (
        EmployeeChatRoutes,
        EmployeeChatRoutesPorts,
    )

    actor = trusted_actor(user_id=71, tenant_id=1)
    monkeypatch.setenv("XCAGI_DIALOGUE_MEMORY_DIR", str(tmp_path / "memory"))

    @contextmanager
    def db():
        with actor.factory() as session:
            yield session

    monkeypatch.setattr("app.application.task_conversation_store.get_db", db)
    monkeypatch.setattr(conversation_service, "get_db", db)
    monkeypatch.setattr(conversation_service, "notify_user", lambda **_: None)
    if not sql_saved:
        monkeypatch.setattr(
            conversation_service.ConversationService,
            "save_turn",
            Mock(side_effect=OSError(errno.EIO, "injected history fault")),
        )
    execute = Mock(return_value={"success": True, "run_id": "mobile-original-run"})
    routes = EmployeeChatRoutes(
        EmployeeChatRoutesPorts(
            extract_employee_failure_text=lambda _: "",
            chunk_employee_reply=lambda text: [text],
            extract_employee_reply_text=lambda _: "原任务的结果",
            sse_line=lambda item: ("data: " + json.dumps(item) + "\n\n").encode(),
            execute_employee=execute,
        ),
        lambda: SimpleNamespace(id=actor.user_id),
    )
    app = FastAPI()
    app.include_router(routes.router, prefix="/api/mobile/v1")
    body = {"message": "原任务", "conversation_id": "mobile-settlement", "turn_id": "same"}
    original_write = memory._write
    fault_count = 0

    def fail_first_settlement(key, data):
        nonlocal fault_count
        if not fault_count and any(row.get("role") == "assistant" for row in data["turns"]):
            fault_count += 1
            raise OSError(errno.ENOSPC, "injected snapshot fault")
        original_write(key, data)

    def result(response):
        assert response.status_code == 200, response.text
        events = [
            json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")
        ]
        return next(event["result"] for event in events if event.get("type") == "done")

    monkeypatch.setattr(memory, "_write", fail_first_settlement)
    path = "/api/mobile/v1/employees/test-employee/chat/stream"
    with TestClient(app) as client:
        first = result(client.post(path, headers=actor.headers, json=body))
        assert first["history_persistence"]["status"] == ("saved" if sql_saved else "failed")
        repeated = result(client.post(path, headers=actor.headers, json=body))
        if sql_saved:
            assert repeated["execution_state"] == "completed"
            assert repeated["run_id"] == "mobile-original-run"
            assert repeated["response"] == "原任务的结果"
        else:
            assert not repeated["success"]
            assert repeated["execution_state"] in {"interrupted", "unknown"}
        assert first["turn_persistence"]["status"] == "failed"
        execute.assert_called_once()
        with actor.factory() as session:
            assert session.query(AIConversation).count() == (2 if sql_saved else 0)
        with actor.factory.begin() as session:
            session.delete(session.get(Session, actor.session_row_id))
        denied = client.post(path, headers=actor.headers, json=body)
        assert denied.status_code in {401, 403}
        execute.assert_called_once()
    assert not memory._INFLIGHT


@pytest.mark.parametrize("read_fault", ["io", "json", "shape"])
def test_unreadable_admission_never_reexecutes_when_both_result_stores_failed(
    dialogue_db, monkeypatch, tmp_path, read_fault
):
    monkeypatch.setenv("XCAGI_DIALOGUE_MEMORY_DIR", str(tmp_path / "memory"))
    context = {
        "local_user_id": 1,
        "tenant_id": 1,
        "conversation_id": "unreadable-original",
        "turn_id": "same",
    }
    assert memory.prepare_chat_turn("original action", context) is None
    projection = memory._path(memory.conversation_key(context))
    original_bytes = projection.read_bytes()
    with monkeypatch.context() as failing:
        failing.setattr(memory, "_write", Mock(side_effect=OSError(errno.EIO, "injected")))
        with pytest.raises(OSError):
            memory.settle_chat_turn("original action", context, {"response": "done"}, "completed")
    original_read = Path.read_bytes

    def read(path):
        if path != projection:
            return original_read(path)
        if read_fault == "io":
            raise OSError(errno.EIO, "injected projection outage")
        return b"{broken" if read_fault == "json" else b"[]"

    with monkeypatch.context() as failing:
        failing.setattr(Path, "read_bytes", read)
        with pytest.raises((OSError, ValueError)):
            memory.prepare_chat_turn("original action", dict(context))
    assert projection.read_bytes() == original_bytes
    replay = memory.prepare_chat_turn("original action", dict(context))
    assert replay["data"]["replay"]
    assert not replay["success"]
