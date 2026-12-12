"""同步 outbox 补推调度器：有积压才推，无积压不碰网络。"""

from __future__ import annotations

import pytest

from app.desktop_runtime import sync_outbox_scheduler as scheduler


class _FakeSyncDb:
    def __init__(self, pending: list[dict]):
        self._pending = pending

    def get_pending_outbox(self, limit: int = 100):
        return self._pending[:limit]


def test_push_skips_network_when_outbox_empty(monkeypatch):
    monkeypatch.setattr("app.db.xcmax_sync.SyncDb", lambda: _FakeSyncDb([]))

    def _fail_push(**_kwargs):
        raise AssertionError("should not push when outbox is empty")

    monkeypatch.setattr("app.application.xcmax_sync_app.push_outbox", _fail_push)
    result = scheduler.push_pending_outbox_once()
    assert result == {"sent": 0, "failed": 0, "total_pending": 0}


def test_push_delegates_when_outbox_has_pending(monkeypatch):
    monkeypatch.setenv("XCMAX_REMOTE_HOST", "peer.example.test")
    monkeypatch.setattr(
        "app.db.xcmax_sync.SyncDb",
        lambda: _FakeSyncDb([{"id": 1, "entity_type": "private_mod_delivery"}]),
    )
    calls: list[dict] = []

    def _push(**kwargs):
        calls.append(kwargs)
        return {"sent": 1, "failed": 0, "total_pending": 1}

    monkeypatch.setattr("app.application.xcmax_sync_app.push_outbox", _push)
    result = scheduler.push_pending_outbox_once()
    assert result["sent"] == 1
    assert len(calls) == 1
    assert calls[0]["remote_host"] == "peer.example.test"


def test_scheduler_does_not_start_under_pytest():
    scheduler.start_sync_outbox_scheduler()
    assert scheduler._thread is None


def test_scheduler_disabled_by_env(monkeypatch):
    monkeypatch.setenv("XCMAX_SYNC_AUTO_PUSH", "0")
    assert scheduler._enabled() is False
    monkeypatch.setenv("XCMAX_SYNC_AUTO_PUSH", "1")
    assert scheduler._enabled() is True


def test_interval_respects_env_and_minimum(monkeypatch):
    monkeypatch.setenv("XCMAX_SYNC_PUSH_INTERVAL_SECONDS", "5")
    assert scheduler._interval_seconds() == 30
    monkeypatch.setenv("XCMAX_SYNC_PUSH_INTERVAL_SECONDS", "300")
    assert scheduler._interval_seconds() == 300
    monkeypatch.delenv("XCMAX_SYNC_PUSH_INTERVAL_SECONDS")
    assert scheduler._interval_seconds() == 120


def test_shutdown_timeout_keeps_thread_ownership(monkeypatch):
    from unittest.mock import Mock

    worker, stop = Mock(), Mock()
    worker.is_alive.return_value = True
    monkeypatch.setattr(scheduler, "_thread", worker)
    monkeypatch.setattr(scheduler, "_stop_event", stop)
    scheduler.stop_sync_outbox_scheduler(timeout=0)
    assert scheduler._thread is worker and scheduler._stop_event is stop
    stop.set.assert_called_once()


@pytest.mark.parametrize("cancel_restart", [False, True])
def test_restart_during_slow_shutdown_keeps_one_sender(monkeypatch, cancel_restart):
    import threading

    entered, release, resumed = threading.Event(), threading.Event(), threading.Event()
    senders = []

    def push():
        senders.append(threading.current_thread())
        if len(senders) == 1:
            entered.set()
            release.wait(10)
        else:
            resumed.set()

    monkeypatch.delenv("PYTEST_CURRENT_TEST")
    monkeypatch.setenv("XCMAX_SYNC_AUTO_PUSH", "1")
    monkeypatch.setattr(scheduler, "_INITIAL_DELAY_SECONDS", 0)
    monkeypatch.setattr(scheduler, "push_pending_outbox_once", push)
    try:
        scheduler.start_sync_outbox_scheduler()
        assert entered.wait(3)
        scheduler.stop_sync_outbox_scheduler(timeout=0)
        scheduler.start_sync_outbox_scheduler()
        scheduler.start_sync_outbox_scheduler()
        assert len(senders) == 1
        if cancel_restart:
            scheduler.stop_sync_outbox_scheduler(timeout=0)
        release.set()
        if not cancel_restart:
            assert resumed.wait(3)
            assert senders == [scheduler._thread, scheduler._thread]
    finally:
        release.set()
        scheduler.stop_sync_outbox_scheduler()
    assert len(senders) == (1 if cancel_restart else 2)
    assert scheduler._thread is None
