"""Regression for stale process-local snapshots in the shared workbench store."""

import asyncio
import json
import multiprocessing as mp
from pathlib import Path
from queue import Empty

import pytest

from modstore_server.workbench.sessions import SessionProgress, SessionStore, session_filename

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
        "id": SID,
        "user_id": 1,
        "status": "running",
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


def _competing_write(root, actor, ready, start, entered, finish, result):
    store = _store(root)
    store.hydrate(SID)
    ready.set()
    assert start.wait(10)
    original_write = store._write

    def controlled_write(path, session):
        entered.put(actor)
        if actor == "first":
            assert finish.wait(10)
        original_write(path, session)

    store._write = controlled_write
    store.data[SID].update(status="done", artifact={"writer": actor})
    result.put((actor, store.persist(SID)))


def test_only_one_worker_can_commit_the_same_observed_revision(tmp_path):
    store = _store(tmp_path)
    store.data[SID] = {"id": SID, "user_id": 1, "status": "running"}
    assert store.persist(SID)
    ctx = mp.get_context("spawn")
    first_ready, second_ready = ctx.Event(), ctx.Event()
    first_start, second_start, finish = ctx.Event(), ctx.Event(), ctx.Event()
    entered, result = ctx.Queue(), ctx.Queue()
    children = [
        ctx.Process(
            target=_competing_write,
            args=(str(tmp_path), actor, ready, start, entered, finish, result),
        )
        for actor, ready, start in (
            ("first", first_ready, first_start),
            ("second", second_ready, second_start),
        )
    ]
    for child in children:
        child.start()
    try:
        assert first_ready.wait(10) and second_ready.wait(10)
        first_start.set()
        assert entered.get(timeout=10) == "first"
        second_start.set()
        with pytest.raises(Empty):
            entered.get(timeout=0.25)
        finish.set()
        outcomes = dict(result.get(timeout=10) for _ in children)
        assert outcomes == {"first": True, "second": False}
        for child in children:
            child.join(10)
            assert child.exitcode == 0
        saved = _store(tmp_path).load(SID)
        assert saved["_snapshot_revision"] == 2
        assert saved["status"] == "done" and saved["artifact"] == {"writer": "first"}
        assert saved["id"] == SID and saved["user_id"] == 1
    finally:
        finish.set()
        for child in children:
            if child.is_alive():
                child.terminate()
            child.join(10)
        entered.close()
        result.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["fail", "finish", "task_failsafe"])
@pytest.mark.parametrize("terminal", ["done", "error"])
async def test_late_callbacks_preserve_original_terminal_evidence(tmp_path, operation, terminal):
    owner = _store(tmp_path)
    owner.data[SID] = {
        "id": SID,
        "user_id": 1,
        "status": "running",
        "steps": [{"id": "work", "status": "running"}],
    }
    assert owner.persist(SID)
    stale = _store(tmp_path)
    stale.hydrate(SID)
    owner.data[SID].update(
        status=terminal,
        artifact={"id": "original-result"},
        error="original failure" if terminal == "error" else None,
    )
    owner.data[SID]["steps"][0]["status"] = terminal
    assert owner.persist(SID)
    path = tmp_path / session_filename(SID)
    before = path.read_bytes()
    emitted = []
    progress = SessionProgress(stale, lambda *args: emitted.append(args))
    if operation == "fail":
        await progress.fail(SID, "work", "late failure")
    elif operation == "finish":
        await progress.finish(SID, {"id": "late-result"})
    else:

        async def failed_task():
            raise RuntimeError("late callback failure")

        task = asyncio.create_task(failed_task())
        await asyncio.gather(task, return_exceptions=True)
        stale.task_failsafe(SID)(task)
    assert path.read_bytes() == before
    assert stale.data[SID]["_snapshot_revision"] == 1
    assert emitted == []


@pytest.mark.parametrize("damaged", [b"not-json", b"[]", b"\xffinvalid-utf8"])
def test_corrupt_authoritative_snapshot_is_never_overwritten(tmp_path, damaged):
    store = _store(tmp_path)
    store.data[SID] = {"id": SID, "user_id": 1, "status": "running"}
    assert store.persist(SID)
    path = tmp_path / session_filename(SID)
    path.write_bytes(damaged)
    store.data[SID]["status"] = "done"
    assert store.persist(SID) is False
    with pytest.raises(OSError):
        store.persist(SID, required=True)
    assert path.read_bytes() == damaged
    assert store.data[SID]["_snapshot_revision"] == 1
    assert store.load(SID) is None


def test_legacy_migration_keeps_a_concurrently_committed_snapshot(tmp_path, monkeypatch):
    runtime, legacy = tmp_path / "runtime", tmp_path / "legacy"
    runtime.mkdir()
    legacy.mkdir()
    legacy_path = legacy / session_filename(SID)
    original = {"id": SID, "user_id": 1, "status": "running"}
    legacy_path.write_text(json.dumps(original), encoding="utf-8")
    original_bytes = legacy_path.read_bytes()
    current = _store(runtime)
    current.data[SID] = {
        "id": SID,
        "user_id": 1,
        "status": "done",
        "artifact": {"id": "original-durable-result"},
    }
    read_text = Path.read_text

    def read_with_concurrent_commit(path, *args, **kwargs):
        data = read_text(path, *args, **kwargs)
        if path == legacy_path:
            assert current.persist(SID, required=True)
        return data

    monkeypatch.setattr(Path, "read_text", read_with_concurrent_commit)
    migrating = SessionStore(
        {}, asyncio.Lock(), lambda sid: runtime / session_filename(sid), legacy
    )
    assert migrating.load(SID) == current.data[SID]
    assert (runtime / session_filename(SID)).read_bytes() == json.dumps(
        current.data[SID], ensure_ascii=False
    ).encode("utf-8")
    assert legacy_path.read_bytes() == original_bytes


def test_unavailable_native_lock_rejects_writes_without_soft_fallback(tmp_path, monkeypatch):
    import filelock

    monkeypatch.setattr(filelock, "FileLock", filelock.SoftFileLock)
    store = _store(tmp_path)
    store.data[SID] = {"id": SID, "user_id": 1, "status": "running"}
    assert store.persist(SID) is False
    with pytest.raises(OSError, match="native workbench snapshot lock"):
        store.persist(SID, required=True)
    assert not list(tmp_path.iterdir())
    assert "_snapshot_revision" not in store.data[SID]
