"""Physical SQLite checks for peer page replay and recovery across transactions."""

import multiprocessing
import sqlite3
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing

import pytest

from app.db import xcmax_sync


def _change(number):
    return {"id": number, "entity_id": str(number), "entity_type": "stock", "payload": {"qty": 7}}


def _physical_state(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        ids = [r[0] for r in db.execute("SELECT entity_id FROM sync_inbox ORDER BY id")]
        cursor = db.execute("SELECT value FROM sync_meta WHERE key='remote_cursor'").fetchone()
    return ids, int(cursor[0]) if cursor else 0


@pytest.fixture
def store(tmp_path, monkeypatch):
    path = tmp_path / "peer.db"
    monkeypatch.setattr(xcmax_sync, "_db_path", path)
    return xcmax_sync.SyncDb(), path


def test_cursor_write_failure_rolls_back_inbox_before_retry(store):
    db, path = store
    page = [_change(1), _change(3)]
    with closing(sqlite3.connect(path)) as raw, raw:
        raw.execute(
            "CREATE TRIGGER unavailable BEFORE INSERT ON sync_meta "
            "WHEN NEW.key='remote_cursor' BEGIN SELECT RAISE(ABORT, 'cursor unavailable'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="cursor unavailable"):
        db.store_pulled_changes(page)
    assert _physical_state(path) == ([], 0)
    with closing(sqlite3.connect(path)) as raw, raw:
        raw.execute("DROP TRIGGER unavailable")
    assert db.store_pulled_changes(page) == 2
    assert db.store_pulled_changes(page) == 0
    assert db.store_pulled_changes([_change(3), _change(5)]) == 1
    assert _physical_state(path) == (["1", "3", "5"], 5)
    assert db.enqueue_inbox([_change(1)]) == 1
    assert _physical_state(path) == (["1", "3", "5", "1"], 5)


@pytest.mark.parametrize("page", [[_change(1), _change(1)], [_change(3), _change(1)], [{}]])
def test_invalid_or_unordered_pages_leave_original_checkpoint(store, page):
    db, path = store
    with pytest.raises(ValueError):
        db.store_pulled_changes(page)
    assert _physical_state(path) == ([], 0)


def _worker(path, barrier):
    xcmax_sync._db_path = path
    db = xcmax_sync.SyncDb()
    barrier.wait(timeout=20)
    return db.store_pulled_changes([_change(1), _change(4)])


def test_two_processes_commit_same_received_page_once(store):
    _, path = store
    ctx = multiprocessing.get_context("spawn")
    with ctx.Manager() as manager, ProcessPoolExecutor(max_workers=2, mp_context=ctx) as workers:
        barrier = manager.Barrier(2)
        futures = [workers.submit(_worker, path, barrier) for _ in range(2)]
        assert sorted(f.result(timeout=30) for f in futures) == [0, 2]
    assert _physical_state(path) == (["1", "4"], 4)
