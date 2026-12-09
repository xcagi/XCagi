from __future__ import annotations

import asyncio
import threading
from unittest.mock import MagicMock

import pytest

from app.fastapi_app import enterprise_cs_scheduler as scheduler


@pytest.mark.asyncio
async def test_recovery_scan_releases_event_loop_and_session(monkeypatch):
    owner = threading.get_ident()
    loop = asyncio.get_running_loop()
    released = threading.Event()
    observed = []
    db = MagicMock()

    def execute(_query):
        observed.append(threading.get_ident())
        loop.call_soon_threadsafe(released.set)
        assert released.wait(timeout=2), "recovery scan blocked the event loop"
        return MagicMock(all=lambda: [(11, 7, 23)])

    db.__enter__.return_value = db
    db.execute.side_effect = execute
    monkeypatch.setattr(scheduler, "HostSessionLocal", lambda: db)
    monkeypatch.setattr(scheduler, "_enabled", lambda: True)
    calls = []

    async def process(*args, **kwargs):
        assert threading.get_ident() == owner
        db.__exit__.assert_called_once()
        calls.append((args, kwargs))

    monkeypatch.setattr(scheduler, "process_enterprise_cs_customer_message", process)
    await scheduler.recover_enterprise_cs_messages()
    assert len(observed) == 1 and observed[0] != owner
    assert calls == [((11, 7, 23, ""), {"defer_missing_credential": True})]


@pytest.mark.asyncio
async def test_disabled_recovery_does_not_open_session(monkeypatch):
    session = MagicMock()
    monkeypatch.setattr(scheduler, "HostSessionLocal", session)
    monkeypatch.setattr(scheduler, "_enabled", lambda: False)
    await scheduler.recover_enterprise_cs_messages()
    session.assert_not_called()
