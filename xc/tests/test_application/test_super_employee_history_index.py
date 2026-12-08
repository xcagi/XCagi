"""Bounded reads and original dispatch recovery through the production history repository."""

import json
from concurrent.futures import ThreadPoolExecutor

from app.application.codex_super_employee_service import CodexSuperEmployeeService
from app.application.message_repository import MessageRepository
from app.application.super_employee.common import DISPATCHER_MESSAGE_KIND


def test_cold_owner_page_and_old_dispatch_use_bounded_decrypts(tmp_path, monkeypatch):
    first = CodexSuperEmployeeService(storage_root=tmp_path)
    first._append_messages(
        [
            {
                "user_id": 1,
                "role": "system",
                "kind": DISPATCHER_MESSAGE_KIND,
                "dispatcher": "para_api",
                "task_id": "owned",
                "status": "running",
                "dispatch_request_id": "original",
                "body": "before",
            },
            *(
                {"user_id": 2, "role": "assistant", "body": f"other-{i}", "status": "completed"}
                for i in range(2048)
            ),
            {"user_id": 1, "role": "assistant", "body": "settled"},
        ]
    )
    service = CodexSuperEmployeeService(storage_root=tmp_path)
    fetched = []

    def fetch(task_id):
        fetched.append(task_id)
        return {
            "id": task_id,
            "status": "completed",
            "subtasks": [
                {"id": "sub", "status": "completed", "title": "original result"},
            ],
        }

    monkeypatch.setattr(service, "_fetch_para_task", fetch)
    decoded = []
    original_decode = MessageRepository.decode_line

    def read(line, cipher):
        row = original_decode(line, cipher)
        if row:
            decoded.append(row["user_id"])
        return row

    monkeypatch.setattr(MessageRepository, "decode_line", staticmethod(read))
    (result,) = service.list_messages(user_id=1, limit=1)
    assert fetched == ["owned"]
    assert result["task_id"] == "owned" and result["subtask_id"] == "sub"
    assert decoded.count(2) == 0 and 0 < len(decoded) <= 6
    decoded.clear()
    assert service.list_messages(user_id=1, limit=2)[-1] == result
    assert fetched == ["owned"] and decoded == [1, 1]
    decoded.clear()
    assert service.list_messages(user_id=999, limit=1) == [] and decoded == []
    assert service.list_messages(user_id=2, limit=1)[0]["body"] == "other-2047"


def test_legacy_corrupt_and_concurrent_append_preserve_original_source(tmp_path):
    service = CodexSuperEmployeeService(storage_root=tmp_path)
    source = service._messages.messages_path
    old = {"user_id": 1, "role": "assistant", "body": "old private row"}
    source.write_bytes(json.dumps(old).encode() + b"\ncorrupt\xff\n")
    assert service.list_messages(user_id=1, limit=1)[0]["body"] == old["body"]
    assert source.read_bytes().endswith(b"corrupt\xff\n")
    services = [CodexSuperEmployeeService(storage_root=tmp_path) for _ in range(4)]

    def append(i):
        state = services[i]
        state._append_messages([{"user_id": i + 2, "role": "assistant", "body": str(i)}])
        return state.list_messages(user_id=i + 2, limit=1)[0]["body"]

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(append, range(4))) == ["0", "1", "2", "3"]
    rows = service._messages.read_all_message_rows()
    assert rows[0] == old and {row["user_id"] for row in rows} == {1, 2, 3, 4, 5}
    assert b"old private row" not in service._messages.history_index.path.read_bytes()


def test_saturated_history_fails_quickly_and_releases_worker_slots():
    import asyncio
    from threading import BoundedSemaphore, Event

    from app.fastapi_routes.mobile_extensions.routes_super_employee import SuperEmployeeRoutes

    async def exercise():
        routes = object.__new__(SuperEmployeeRoutes)
        routes._history_slots = BoundedSemaphore(1)
        started, release = Event(), Event()

        def read(*_):
            started.set()
            assert release.wait(3)
            return "owned page"

        routes._messages = read
        active = asyncio.create_task(routes._history_read(None, "codex", 1, None, "", ""))
        assert await asyncio.to_thread(started.wait, 3)
        try:
            busy = await asyncio.wait_for(routes._history_read(None, "codex", 1, None, "", ""), 0.5)
            assert busy.status_code == 503 and busy.headers["Retry-After"] == "1"
        finally:
            release.set()
        assert await active == "owned page"
        assert await routes._history_read(None, "codex", 1, None, "", "") == "owned page"

    asyncio.run(exercise())
