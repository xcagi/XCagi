"""Regression for stale process-local snapshots in the shared workbench store."""

import asyncio
import json
import multiprocessing as mp
import os
from pathlib import Path

import pytest

from modstore_server.workbench.sessions import SessionProgress, SessionStore, session_filename

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX market service worker lock")
SID = "a" * 24


def _store(root):
    return SessionStore({}, asyncio.Lock(), lambda sid: Path(root) / session_filename(sid))


def _late_progress(root, ready, release, queue):
    store = _store(root)
    store.hydrate(SID)
    ready.set()
    assert release.wait(10)
    emitted = []
    progress = SessionProgress(store, lambda *args: emitted.append(args))
    asyncio.run(progress.set_step(SID, "work", "running"))
    asyncio.run(progress.set_step(SID, "work", "skipped"))
    queue.put(len(emitted))


@pytest.mark.parametrize(
    "terminal,evidence",
    [("done", {"artifact": {"id": "original"}}), ("error", {"error": "original"})],
)
def test_stale_worker_does_not_replace_terminal_snapshot(tmp_path, terminal, evidence):
    store = _store(tmp_path)
    store.data[SID] = {
        "id": SID, "user_id": 1, "status": "running",
        "steps": [{"id": "work", "status": "running"}],
    }
    assert store.persist(SID)
    ctx = mp.get_context("spawn")
    ready, release, queue = ctx.Event(), ctx.Event(), ctx.Queue()
    child = ctx.Process(target=_late_progress, args=(str(tmp_path), ready, release, queue))
    child.start()
    try:
        assert ready.wait(10)
        store.data[SID].update(status=terminal, **evidence)
        store.data[SID]["steps"][0]["status"] = terminal
        assert store.persist(SID)
        before = (tmp_path / session_filename(SID)).read_bytes()
        release.set()
        assert queue.get(timeout=10) == 0
        child.join(10)
        assert child.exitcode == 0
        assert (tmp_path / session_filename(SID)).read_bytes() == before
        fresh = _store(tmp_path)
        fresh.hydrate(SID)
        assert fresh.data[SID]["status"] == terminal
        assert all(fresh.data[SID][key] == value for key, value in evidence.items())
    finally:
        if child.is_alive():
            child.terminate()
        child.join(10)
        queue.close()


def test_same_worker_updates_and_legacy_snapshot(tmp_path):
    store = _store(tmp_path)
    path = tmp_path / session_filename(SID)
    path.write_text(json.dumps({"id": SID, "user_id": 1, "status": "running", "steps": []}))
    store.hydrate(SID)
    store.data[SID]["status"] = "done"
    assert store.persist(SID)
    store.data[SID]["verified_artifacts"] = ["ok"]
    assert store.persist(SID)
    fresh = _store(tmp_path)
    fresh.hydrate(SID)
    assert fresh.data[SID]["_snapshot_revision"] == 2
    assert fresh.data[SID]["verified_artifacts"] == ["ok"]


def test_owner_conflict_and_failed_write_preserve_original(tmp_path, monkeypatch):
    store = _store(tmp_path)
    store.data[SID] = {"id": SID, "user_id": 1, "status": "running"}
    assert store.persist(SID)
    path = tmp_path / session_filename(SID)
    before = path.read_bytes()
    other = _store(tmp_path)
    other.hydrate(SID)
    other.data[SID]["user_id"] = 2
    assert not other.persist(SID)
    assert path.read_bytes() == before

    def fail(*args):
        raise OSError("synthetic")

    monkeypatch.setattr(SessionStore, "_write", staticmethod(fail))
    store.data[SID]["status"] = "done"
    assert not store.persist(SID)
    assert store.data[SID]["_snapshot_revision"] == 1
    assert path.read_bytes() == before


def test_required_conflict_raises(tmp_path):
    store = _store(tmp_path)
    store.data[SID] = {"id": SID, "user_id": 1, "status": "running"}
    assert store.persist(SID, required=True)
    other = _store(tmp_path)
    other.hydrate(SID)
    store.data[SID]["status"] = "done"
    assert store.persist(SID, required=True)
    with pytest.raises(OSError, match="revision conflict"):
        other.persist(SID, required=True)
    assert _store(tmp_path).load(SID)["status"] == "done"
