"""The generic delivery retry must not replay specialist sessions."""

import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from modstore_server.workbench.session_api import retry_workbench_session
from modstore_server.workbench.sessions import SessionStore, session_filename


def _ports(old):
    persisted = []

    def persist(sid, *, required=False):
        assert required
        persisted.append(sid)

    sessions = SimpleNamespace(
        lock=asyncio.Lock(),
        data={"old": old} if old is not None else {},
        hydrate=lambda sid: None,
        persist=persist,
        task_failsafe=lambda sid: lambda task: task.result(),
    )
    return SimpleNamespace(sessions=sessions, run_pipeline=AsyncMock()), persisted


@pytest.mark.parametrize(
    "intent", ["butler_all_hands_report", "butler", "digest_vibe_prep", "unknown"]
)
@pytest.mark.parametrize("status", ["error", "running", "done"])
@pytest.mark.parametrize("checkpoint", [False, True])
def test_specialist_retry_rejected_without_new_session(intent, status, checkpoint):
    async def run():
        old = {
            "user_id": 1,
            "intent": intent,
            "status": status,
            "planning_record": {"progress": {}},
        }
        if checkpoint:
            old["_pipeline_checkpoint"] = {
                "failed_step": "generate",
                "res": {"ok": True},
                "pack_dir": "/unused",
            }
        original = deepcopy(old)
        ports, persisted = _ports(old)
        with pytest.raises(HTTPException) as err:
            await retry_workbench_session("old", SimpleNamespace(id=1), ports=ports)
        assert err.value.status_code == 409
        assert ports.sessions.data == {"old": original}
        assert not persisted
        ports.run_pipeline.assert_not_called()

    asyncio.run(run())


def test_specialist_planning_intent_cannot_enter_delivery_retry():
    async def run():
        old = {
            "user_id": 1,
            "intent": "employee",
            "planning_record": {"intent": "butler_all_hands_report"},
        }
        ports, persisted = _ports(old)
        with pytest.raises(HTTPException) as err:
            await retry_workbench_session("old", SimpleNamespace(id=1), ports=ports)
        assert err.value.status_code == 409
        assert not persisted
        ports.run_pipeline.assert_not_called()

    asyncio.run(run())


@pytest.mark.parametrize(
    "old,expected",
    [
        (None, 404),
        ({"user_id": 2, "intent": "butler_all_hands_report"}, 403),
    ],
)
def test_retry_keeps_original_owner_and_missing_session_errors(old, expected):
    async def run():
        ports, persisted = _ports(old)
        with pytest.raises(HTTPException) as err:
            await retry_workbench_session("old", SimpleNamespace(id=1), ports=ports)
        assert err.value.status_code == expected
        assert not persisted
        ports.run_pipeline.assert_not_called()

    asyncio.run(run())


@pytest.mark.parametrize(
    "intent,mode",
    [
        ("employee", "workflow"),
        ("mod", "workflow"),
        ("workflow", "workflow"),
        ("skill", "workflow"),
        ("skill", "script"),
    ],
)
@pytest.mark.parametrize("checkpoint", [False, True])
def test_original_delivery_retry_routes_remain_available(intent, mode, checkpoint):
    async def run():
        old = {
            "user_id": 1,
            "intent": intent,
            "status": "error",
            "planning_record": {"intent": intent, "execution_mode": mode, "brief": "test"},
        }
        if checkpoint:
            old["_pipeline_checkpoint"] = {
                "failed_step": "generate",
                "res": {"ok": True},
                "pack_dir": "/unused",
            }
        ports, persisted = _ports(old)
        result = await retry_workbench_session("old", SimpleNamespace(id=1), ports=ports)
        await asyncio.sleep(0)
        sid = result["session_id"]
        assert result["status"] == "running"
        assert persisted == [sid]
        assert ports.sessions.data[sid]["intent"] == intent
        assert result.get("resumed_from") == ("generate" if checkpoint else None)
        ports.run_pipeline.assert_awaited_once()

    asyncio.run(run())


@pytest.mark.parametrize("checkpoint", [False, True])
@pytest.mark.parametrize("storage", ["healthy", "missing_directory", "target_directory"])
def test_retry_requires_durable_snapshot_and_preserves_original(
    tmp_path, monkeypatch, checkpoint, storage
):
    async def run():
        old_sid, new_sid = "a" * 24, "b" * 24
        old = {
            "id": old_sid,
            "user_id": 1,
            "intent": "employee",
            "status": "error",
            "planning_record": {"execution_mode": "workflow", "brief": "test"},
        }
        if checkpoint:
            old["_pipeline_checkpoint"] = {
                "failed_step": "generate",
                "res": {"ok": True},
                "pack_dir": "/unused",
            }
        original = deepcopy(old)
        store = SessionStore(
            {old_sid: old}, asyncio.Lock(), lambda sid: tmp_path / session_filename(sid)
        )
        store.persist(old_sid)
        old_path = store.path_for(old_sid)
        original_bytes = old_path.read_bytes()
        store.data.clear()
        new_path = tmp_path / session_filename(new_sid)
        if storage == "missing_directory":
            new_path = tmp_path / "missing" / session_filename(new_sid)
        elif storage == "target_directory":
            new_path.mkdir()
        store.path_for = lambda sid: old_path if sid == old_sid else new_path
        monkeypatch.setattr(
            "modstore_server.workbench.session_api.uuid.uuid4",
            lambda: SimpleNamespace(hex=new_sid + "0" * 8),
        )

        launched_snapshots = []

        def read_snapshot_before_launch(sid, *_args):
            fresh = SessionStore({}, asyncio.Lock(), store.path_for)
            launched_snapshots.append(fresh.load(sid))

        pipeline = AsyncMock(side_effect=read_snapshot_before_launch)
        ports = SimpleNamespace(sessions=store, run_pipeline=pipeline)
        if storage == "healthy":
            result = await retry_workbench_session(old_sid, SimpleNamespace(id=1), ports=ports)
            await asyncio.sleep(0)
            assert result["session_id"] == new_sid
            assert result["status"] == "running"
            assert result.get("resumed_from") == ("generate" if checkpoint else None)
            pipeline.assert_awaited_once()
            assert launched_snapshots == [store.data[new_sid]]
            assert launched_snapshots[0]["status"] == "running"
        else:
            with pytest.raises(HTTPException) as err:
                await retry_workbench_session(old_sid, SimpleNamespace(id=1), ports=ports)
            assert err.value.status_code == 503
            assert str(tmp_path) not in err.value.detail
            await asyncio.sleep(0)
            pipeline.assert_not_called()
            assert new_sid not in store.data
            assert not new_path.is_file()

        assert old_path.read_bytes() == original_bytes
        assert store.data[old_sid] == original
        fresh = SessionStore({}, asyncio.Lock(), store.path_for)
        fresh.hydrate(old_sid)
        assert fresh.data[old_sid] == original
        assert not list(tmp_path.rglob("*.tmp"))

    asyncio.run(run())
