"""Bounded ACK observations must reach older requests without replaying writes."""

import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest

from app.application.super_employee.messages import MessageSynchronizer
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
