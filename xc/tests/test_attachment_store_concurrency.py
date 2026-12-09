"""Regression for attachment store concurrent mutations (#1535)."""

from __future__ import annotations

import multiprocessing
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from app.application.attachment_artifacts import store as store_module
from app.application.attachment_artifacts.models import ArtifactRecord, ArtifactScope, SheetInfo
from app.application.attachment_artifacts.store import ArtifactStore

SCOPE = ArtifactScope(owner_user_id="101", tenant_id="7")
ARTIFACT_ID = "a" * 40


def _record() -> ArtifactRecord:
    return ArtifactRecord(
        id=ARTIFACT_ID,
        name="test.csv",
        suffix=".csv",
        size=10,
        sha1=ARTIFACT_ID,
        created_at="2026-12-08T00:00:00",
        sheets=[SheetInfo(name="data", row_count=1, rows=[["value"]])],
    )


def _assert_deleted(store: ArtifactStore) -> None:
    assert store.list_all() == []
    assert store.get(ARTIFACT_ID) is None
    assert store.load_rows(ARTIFACT_ID) == {}


def _pause_after_rows(ready: Any, resume: Any) -> None:
    original = store_module._write_json

    def pause(path: Path, payload: Any) -> None:
        original(path, payload)
        if path.name == f"{ARTIFACT_ID}.rows.json":
            ready.set()
            assert resume.wait(15)

    store_module._write_json = pause


def _save_process(root: Path, ready: Any, resume: Any, results: Any) -> None:
    _pause_after_rows(ready, resume)
    results.put(ArtifactStore(root, scope=SCOPE).save(_record()).id)


def _delete_process(root: Path, started: Any, done: Any, results: Any) -> None:
    store = ArtifactStore(root, scope=SCOPE)
    started.set()
    results.put(store.delete(ARTIFACT_ID))
    done.set()


def test_reupload_delete_threads(tmp_path: Path, monkeypatch: Any) -> None:
    store = ArtifactStore(tmp_path, scope=SCOPE)
    store.save(_record())
    ready, resume, started = threading.Event(), threading.Event(), threading.Event()
    original = store_module._write_json
    monkeypatch.setattr(store_module, "_write_json", original)
    _pause_after_rows(ready, resume)

    def delete() -> bool:
        started.set()
        return ArtifactStore(tmp_path, scope=SCOPE).delete(ARTIFACT_ID)

    with ThreadPoolExecutor(max_workers=2) as pool:
        save_future = pool.submit(store.save, _record())
        try:
            assert ready.wait(10)
            delete_future = pool.submit(delete)
            assert started.wait(10)
            # Give the old, unlocked implementation a chance to finish deleting.
            threading.Event().wait(0.2)
        finally:
            resume.set()
        assert save_future.result(timeout=10).id == ARTIFACT_ID
        assert delete_future.result(timeout=10) is True
    _assert_deleted(store)


def test_reupload_delete_processes(tmp_path: Path) -> None:
    store = ArtifactStore(tmp_path, scope=SCOPE)
    store.save(_record())
    ctx = multiprocessing.get_context("spawn")
    ready, resume, started, done = (ctx.Event() for _ in range(4))
    results = ctx.Queue()
    save = ctx.Process(target=_save_process, args=(tmp_path, ready, resume, results))
    delete = ctx.Process(target=_delete_process, args=(tmp_path, started, done, results))
    save.start()
    try:
        assert ready.wait(10)
        delete.start()
        assert started.wait(10)
        done.wait(0.5)
        resume.set()
        assert {results.get(timeout=10), results.get(timeout=10)} == {ARTIFACT_ID, True}
        save.join(10)
        delete.join(10)
        assert save.exitcode == delete.exitcode == 0
        _assert_deleted(store)
    finally:
        resume.set()
        for process in (save, delete):
            if process.pid is not None and process.is_alive():
                process.terminate()
                process.join(5)
        results.close()
        results.join_thread()


def test_delete_then_reupload_keeps_scope_and_rows(tmp_path: Path) -> None:
    store = ArtifactStore(tmp_path, scope=SCOPE)
    store.save(_record())
    other = ArtifactStore(tmp_path, scope=ArtifactScope(owner_user_id="101", tenant_id="8"))
    assert other.delete(ARTIFACT_ID) is False
    assert store.delete(ARTIFACT_ID) is True
    store.save(_record())
    assert store.get(ARTIFACT_ID) is not None
    assert store.load_rows(ARTIFACT_ID) == {"data": [["value"]]}
    assert [item["id"] for item in store.list_all()] == [ARTIFACT_ID]
    assert other.load_rows(ARTIFACT_ID) == {}


def test_other_partition_reads_while_original_transaction_is_still_open(tmp_path: Path) -> None:
    first = ArtifactStore(tmp_path, scope=SCOPE)
    second = ArtifactStore(tmp_path, scope=ArtifactScope(owner_user_id="101", tenant_id="8"))
    second.save(_record())
    with ThreadPoolExecutor(max_workers=1) as pool:
        with first._locked():
            other_read = pool.submit(second.list_all)
            assert [entry["id"] for entry in other_read.result(timeout=3)] == [ARTIFACT_ID]
    assert first.list_all() == []
