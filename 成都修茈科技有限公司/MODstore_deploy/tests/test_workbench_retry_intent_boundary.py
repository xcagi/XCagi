"""The generic delivery retry must not replay specialist sessions."""

import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from modstore_server.workbench.session_api import retry_workbench_session


def _ports(old):
    persisted = []
    sessions = SimpleNamespace(
        lock=asyncio.Lock(),
        data={"old": old} if old is not None else {},
        hydrate=lambda sid: None,
        persist=persisted.append,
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
