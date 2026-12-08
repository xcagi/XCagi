"""Real file and process interruption checks for the original attachment store (#1535)."""

import json
import multiprocessing
import os
from pathlib import Path

import pytest

from app.application.attachment_artifacts import store as store_module
from app.application.attachment_artifacts.models import ArtifactRecord, ArtifactScope, SheetInfo
from app.application.attachment_artifacts.store import ArtifactStore

SCOPE = ArtifactScope("101", "7", "mod", "conversation")
KEY = "a" * 40
EXISTING = "b" * 40


def sample(key=KEY):
    return ArtifactRecord(
        key,
        "example.csv",
        ".csv",
        12,
        key,
        "2026-12-08",
        sheets=[SheetInfo("data", row_count=1, rows=[["12"]])],
    )


def interrupted_writer(root, action, stop_after):
    store = ArtifactStore(root, scope=SCOPE)
    original = store_module._write_json

    def write(path, data):
        original(path, data)
        if path.name == stop_after:
            os._exit(73)

    store_module._write_json = write
    if action == "save":
        store.save(sample())
        return

    # Force an actual process exit after the record was deleted but before the index was updated.
    unlink = Path.unlink

    def remove(path, *args, **kwargs):
        result = unlink(path, *args, **kwargs)
        if path.name == stop_after:
            os._exit(73)
        return result

    Path.unlink = remove
    store.delete(KEY)


@pytest.mark.parametrize(
    ("action", "stop_after"),
    [
        ("save", KEY + ".json"),
        ("save", KEY + ".rows.json"),
        ("save", "index.json"),
        ("delete", KEY + ".json"),
        ("delete", "index.json"),
    ],
)
def test_reopen_after_process_interruption(tmp_path, action, stop_after):
    store = ArtifactStore(tmp_path, scope=SCOPE)
    store.save(sample(EXISTING))
    if action == "delete":
        store.save(sample())
    process = multiprocessing.get_context("spawn").Process(
        target=interrupted_writer,
        args=(tmp_path, action, stop_after),
    )
    process.start()
    process.join(15)
    if process.is_alive():
        process.kill()
        process.join()
    assert process.exitcode == 73
    with pytest.raises(OSError, match="待恢复"):
        store.unreadable_index_ids()
    # A different conversation can complete local recovery but cannot observe the artifact.
    other = ArtifactStore(tmp_path, scope=ArtifactScope("101", "7", "mod", "another"))
    assert other.get(KEY) is None
    for _ in range(2):
        reopened = ArtifactStore(tmp_path, scope=SCOPE)
        assert reopened.unreadable_index_ids() == []
        assert reopened.get(EXISTING).id == EXISTING
        assert bool(reopened.get(KEY)) == (action == "save")
        assert reopened.load_rows(KEY) == ({"data": [["12"]]} if action == "save" else {})
        assert {item["id"] for item in reopened.list_all()} == (
            {KEY, EXISTING} if action == "save" else {EXISTING}
        )


def test_historical_orphan_review_is_scoped_and_read_only(tmp_path):
    store = ArtifactStore(tmp_path, scope=SCOPE)
    store.save(sample())
    store._record_path(KEY).unlink()
    before = {p.name: p.read_bytes() for p in store.root.iterdir() if p.suffix == ".json"}
    assert store.unreadable_index_ids() == [KEY]
    other = ArtifactStore(tmp_path, scope=ArtifactScope("101", "7", "mod", "other"))
    assert other.unreadable_index_ids() == []
    assert not store.delete(KEY)
    assert {p.name: p.read_bytes() for p in store.root.iterdir() if p.suffix == ".json"} == before


def test_invalid_index_is_preserved_and_failed_save_leaves_no_intent(tmp_path):
    store = ArtifactStore(tmp_path, scope=SCOPE)
    store.index_path.write_text("{", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        store.save(sample())
    assert store.index_path.read_text() == "{"
    assert not store._pending.exists()
    assert not store._record_path(KEY).exists()


def test_storage_failure_surfaces_before_recovery(tmp_path, monkeypatch):
    store = ArtifactStore(tmp_path, scope=SCOPE)
    write = store_module._write_json

    def fail_index(path, data):
        if path == store.index_path:
            raise OSError("simulated full disk")
        write(path, data)

    with monkeypatch.context() as fault:
        fault.setattr(store_module, "_write_json", fail_index)
        with pytest.raises(OSError, match="full disk"):
            store.save(sample())
        with pytest.raises(OSError, match="full disk"):
            store.get(KEY)
        with pytest.raises(OSError, match="待恢复"):
            store.unreadable_index_ids()
    assert store.get(KEY).id == KEY
    assert store.load_rows(KEY) == {"data": [["12"]]}
    assert [row["id"] for row in store.list_all()] == [KEY]
