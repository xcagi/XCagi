"""Bounded ACK observations must reach older requests without replaying writes."""

import json
import sqlite3
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace

import httpx
import pytest

from app.application.codex_super_employee_service import CodexSuperEmployeeService
from app.application.super_employee.messages import MessageSynchronizer
from app.application.super_employee.profiles import CODEX_PROFILE
from app.application.super_employee_service import SuperEmployeeService
from app.domain.super_employee import DISPATCHER_MESSAGE_KIND
from app.infrastructure.persistence.super_employee_history_index import HistoryIndex, RecoveryRows


def _init(db):
    db.executescript(
        "CREATE TABLE rows(n INTEGER PRIMARY KEY,pos INTEGER,width INTEGER,"
        "request BLOB,task BLOB,owner BLOB,pending INTEGER);"
        "CREATE INDEX pending ON rows(owner,pending,n);"
        "CREATE TABLE pending_cursor(owner BLOB PRIMARY KEY,before_n INTEGER NOT NULL);"
    )


def _add(db, n, owner=b"a", pending=1):
    db.execute(
        "INSERT INTO rows VALUES(?,?,?,?,?,?,?)", (n, 0, 1, str(n).encode(), b"", owner, pending)
    )


def _ids(db, owner=b"a"):
    return [r[0] for r in HistoryIndex.select_pending(db, owner)]


@pytest.mark.parametrize("size", [9, 17, 100])
def test_oldest_reached_within_bounded_rounds(size):
    with closing(sqlite3.connect(":memory:")) as db:
        _init(db)
        for n in range(1, size + 1):
            _add(db, n)
        _add(db, size + 1, b"b")
        _add(db, size + 2, pending=0)
        seen = []
        for _ in range((size + 7) // 8):
            batch = _ids(db)
            assert len(batch) <= 8
            seen.extend(batch)
        assert seen == list(range(size, 0, -1))
        assert _ids(db) == list(range(size, size - 8, -1))


def test_cursor_survives_reopen_and_new_arrivals(tmp_path):
    path = tmp_path / "index.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        _init(db)
        for n in range(1, 18):
            _add(db, n)
        assert _ids(db) == list(range(17, 9, -1))
    with closing(sqlite3.connect(path)) as db, db:
        for n in range(18, 38):
            _add(db, n)
        assert _ids(db) == list(range(9, 1, -1))
        assert _ids(db) == [1]
        assert _ids(db) == list(range(37, 29, -1))


def test_independent_owner_and_empty_pending_cursor():
    with closing(sqlite3.connect(":memory:")) as db:
        _init(db)
        for n in range(1, 10):
            _add(db, n)
        _add(db, 20, b"b")
        assert _ids(db) == list(range(9, 1, -1))
        assert _ids(db, b"b") == [20]
        assert _ids(db) == [1]
        db.execute("UPDATE rows SET pending=0 WHERE owner=?", (b"a",))
        assert _ids(db) == []
        assert db.execute("SELECT 1 FROM pending_cursor WHERE owner=?", (b"a",)).fetchone() is None


def _row(n, owner=7, status="dispatch_unknown"):
    return {
        "user_id": owner,
        "kind": DISPATCHER_MESSAGE_KIND,
        "dispatcher": "para_api",
        "status": status,
        "dispatch_request_id": str(n),
    }


def test_fallback_rotation_and_index_selected_rows(tmp_path, monkeypatch):
    repository = SimpleNamespace(messages_path=tmp_path / "history.jsonl")
    sync = MessageSynchronizer(None, repository, SimpleNamespace(write_rows=lambda rows: None))
    rows = [_row(n) for n in range(1, 18)] + [_row(99, 8), _row(98, status="completed")]
    observed = []

    def read_receipt(*, user_id, request_id, task_id):
        assert user_id == 7
        observed.append(int(request_id))
        return None

    monkeypatch.setattr(sync, "read_dispatch_receipt", read_receipt)

    def observe(work):
        observed.clear()
        sync._reconcile_pending_dispatches(user_id=7, rows=work)
        return list(observed)

    assert observe(rows) == list(range(17, 9, -1))
    rows.extend(_row(n) for n in range(18, 38))
    assert observe(rows) == list(range(9, 1, -1))
    assert observe(rows) == [1]
    assert observe(rows) == list(range(37, 29, -1))
    indexed = RecoveryRows(None, None, [], 7, None)
    indexed.extend(rows)
    indexed.pending_rows = [rows[0]]
    assert observe(indexed) == [1]


def test_fallback_cursors_are_isolated_by_history_path_and_owner(tmp_path):
    ports = SimpleNamespace(write_rows=lambda rows: None)
    rows = [_row(n, owner) for n in range(1, 10) for owner in (7, 8)]

    def round_ids(history, owner):
        repository = SimpleNamespace(messages_path=tmp_path / history)
        sync = MessageSynchronizer(None, repository, ports)
        return [int(row["dispatch_request_id"]) for row in sync._pending_observations(owner, rows)]

    first = list(range(9, 1, -1))
    assert round_ids("a", 7) == first
    assert round_ids("b", 7) == first
    assert round_ids("a", 8) == first
    assert round_ids("a", 7) == [1]


@pytest.mark.parametrize(
    "status,flag,remote,expected",
    [
        ("dispatch_pending", True, "completed", "dispatch_pending"),
        ("dispatch_pending", True, "merged", "dispatch_pending"),
        ("dispatch_pending", False, "completed", "dispatch_pending"),
        ("dispatch_unknown", True, "completed", "dispatch_unknown"),
        ("dispatch_unknown", False, "merged", "dispatch_unknown"),
        ("dispatching", False, "completed", "dispatch_unknown"),
        ("running", True, "completed", "dispatch_unknown"),
        ("running", False, "completed", "completed"),
        ("running", False, "merged", "merged"),
        ("running", False, "failed", "failed"),
    ],
)
def test_remote_parent_cannot_complete_unconfirmed_original_request(
    tmp_path, status, flag, remote, expected
):
    service = SuperEmployeeService(CODEX_PROFILE, storage_root=tmp_path)
    row = {
        **_row("original", status=status),
        "task_id": "task-original",
        "reconciliation_required": flag,
        "body": "old",
    }
    task = {"id": "task-original", "status": remote}
    assert service._sync.refresh_dispatcher_row(row, task)
    assert row["status"] == expected
    assert row["task_status"] == remote
    if expected == "dispatch_pending":
        assert "部分设备尚未派发" in row["body"]
    elif expected == "dispatch_unknown":
        assert "待核对" in row["body"]
    else:
        assert row["body"] == service._sync.para_task_status_reply(task)
    assert row["reconciliation_required"] is flag
    assert row["user_id"] == 7 and row["dispatch_request_id"] == "original"
    assert not service._sync.refresh_dispatcher_row(row, task)


@pytest.mark.parametrize("status", ["dispatch_pending", "dispatch_unknown", "running"])
def test_original_indexed_history_preserves_dispatch_state_after_real_http_read(
    tmp_path, monkeypatch, status
):
    calls = []
    task = {
        "id": "task-original",
        "status": "completed",
        "subtasks": [{"id": "sub-first", "status": "completed", "device_id": "first"}],
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            calls.append((self.command, self.path, self.headers.get("Authorization")))
            body = json.dumps({"task": task}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            calls.append((self.command, self.path, self.headers.get("Authorization")))
            self.send_error(405)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv(
        "XCMAX_CODEX_SUPER_EMPLOYEE_PARA_API_URL", f"http://127.0.0.1:{server.server_port}"
    )
    monkeypatch.setenv("XCMAX_CODEX_SUPER_EMPLOYEE_PARA_TOKEN", "synthetic-history-token")

    def fresh_service():
        return CodexSuperEmployeeService(
            storage_root=tmp_path,
            http_client_factory=lambda: httpx.Client(trust_env=False),
        )

    service = fresh_service()
    original = service._messages.message_row(
        user_id=7,
        role="system",
        body="original dispatch receipt",
        created_at="2026-12-09T00:00:00Z",
        request_id="original-request",
        status=status,
        extra={
            "kind": DISPATCHER_MESSAGE_KIND,
            "dispatcher": "para_api",
            "task_id": "task-original",
            "reconciliation_required": status != "running",
        },
    )
    foreign = {**original, "id": "foreign", "user_id": 8, "task_id": "foreign-task"}
    service._messages.append_messages([original, foreign])
    observed = []
    try:
        for _ in range(2):
            service = fresh_service()
            synchronize = service._sync.sync_para_task_updates

            def observe(*, user_id, rows):
                observed.append(isinstance(rows, RecoveryRows))
                return synchronize(user_id=user_id, rows=rows)

            monkeypatch.setattr(service._sync, "sync_para_task_updates", observe)
            page = service.list_messages(user_id=7)
            row = next(item for item in page if item["kind"] == DISPATCHER_MESSAGE_KIND)
            expected = "completed" if status == "running" else status
            assert row["status"] == expected
            assert row["task_status"] == "completed"
            assert row["dispatch_request_id"] == "original-request"
            if status == "dispatch_pending":
                assert "部分设备尚未派发" in row["body"]
            elif status == "dispatch_unknown":
                assert "待核对" in row["body"]
            else:
                assert "任务已完成" in row["body"]
            results = [item for item in page if item["kind"] == CODEX_PROFILE.result_kind]
            assert len(results) == 1 and results[0]["status"] == "completed"
            rows = service._messages.read_all_message_rows()
            assert next(item for item in rows if item["user_id"] == 8) == foreign
            assert len(rows) == 3
            assert not list(service._messages.outbox_dir.glob("*.json"))
        # Fully terminal history is served from the original index without another sync.
        assert observed == ([True] if status == "running" else [True, True])
        assert calls and all(
            call == ("GET", "/api/tasks/task-original", "Bearer synthetic-history-token")
            for call in calls
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
