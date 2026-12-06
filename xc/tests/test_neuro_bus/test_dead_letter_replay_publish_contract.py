"""Replaying a dead letter is not successful when NeuroBus rejects admission."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from app.neuro_bus.dead_letter_queue import (
    DeadLetterQueue,
    DeadLetterReason,
    NeuroBusDLQIntegration,
)
from app.neuro_bus.events.events_base import NeuroEvent


class _Publisher:
    def __init__(self) -> None:
        self.results = [False, True]
        self.seen: list[str] = []

    def publish(self, event: NeuroEvent) -> bool:
        self.seen.append(event.metadata.event_id)
        return self.results.pop(0)


@pytest.mark.parametrize("persistent", [False, True])
def test_replay_publish_rejection_preserves_entry_and_dedup_identity(
    tmp_path, persistent: bool
) -> None:
    path = str(tmp_path / "dead-letter.sqlite3") if persistent else None
    dlq = DeadLetterQueue(storage_path=path)
    try:
        publisher = _Publisher()
        NeuroBusDLQIntegration(dlq).setup_replay_to_bus(publisher)
        event = NeuroEvent(event_type="test.replay", payload={"source": "dlq"})
        entry_id = dlq.enqueue(event, DeadLetterReason.TIMEOUT, "first failure", 0)
        original = dlq.dequeue(entry_id)
        assert original is not None

        assert dlq.replay(entry_id) == (False, "publish_rejected")
        assert dlq.dequeue(entry_id) is not None
        assert dlq._deduplicator.is_replayed(entry_id, original.retry_count) is False
        assert dlq.get_stats()["replayed"] == 0

        assert dlq.replay(entry_id) == (True, "")
        assert publisher.seen == [event.metadata.event_id, event.metadata.event_id]
        assert dlq.get_stats()["replayed"] == 1
        assert dlq.replay(entry_id) == (False, "already_replayed")
    finally:
        dlq.close()


def test_legacy_callback_none_still_means_callback_completed() -> None:
    dlq = DeadLetterQueue()
    observed: list[str] = []
    dlq.on_replay(lambda event: observed.append(event.event_type))
    entry_id = dlq.enqueue(
        NeuroEvent(event_type="test.legacy", payload={}),
        DeadLetterReason.TIMEOUT,
        "first failure",
        0,
    )
    assert dlq.replay(entry_id) == (True, "")
    assert observed == ["test.legacy"]


def test_process_death_after_publish_does_not_republish_unknown_outcome(tmp_path):
    path = tmp_path / "dead-letter.sqlite3"
    receipt = tmp_path / "external-receipt.txt"
    dlq = DeadLetterQueue(storage_path=str(path))
    event = NeuroEvent(event_type="test.crash", payload={})
    event_id = event.metadata.event_id
    entry_id = dlq.enqueue(event, DeadLetterReason.TIMEOUT, "first failure", 0)
    dlq.close()

    script = """
import os
import sys
from pathlib import Path
from app.neuro_bus.dead_letter_queue import DeadLetterQueue

queue = DeadLetterQueue(storage_path=sys.argv[1])

def publish(event):
    Path(sys.argv[3]).write_text(event.metadata.event_id, encoding="utf-8")
    os._exit(17)

queue.on_replay(publish)
queue.replay(sys.argv[2])
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(path), entry_id, str(receipt)],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 17, result.stderr
    assert receipt.read_text(encoding="utf-8") == event_id

    reopened = DeadLetterQueue(storage_path=str(path))
    seen: list[str] = []
    try:
        reopened.on_replay(lambda incoming: seen.append(incoming.metadata.event_id))
        assert reopened.replay(entry_id) == (False, "replay_outcome_unknown")
        assert reopened.dequeue(entry_id) is not None
        assert reopened.get_stats()["replayed"] == 0
        assert seen == []
    finally:
        reopened.close()


def test_persistent_replay_audit_only_advances_after_acceptance(tmp_path):
    path = str(tmp_path / "joint.sqlite3")
    first = DeadLetterQueue(storage_path=path)
    publisher = _Publisher()
    event = NeuroEvent(event_type="test.joint", payload={})
    try:
        NeuroBusDLQIntegration(first).setup_replay_to_bus(publisher)
        entry_id = first.enqueue(event, DeadLetterReason.TIMEOUT, "first failure", 0)
        assert first.replay(entry_id) == (False, "publish_rejected")
        assert first.dequeue(entry_id) is not None
        assert [row["action"] for row in first.get_audit_history(entry_id)] == ["enqueued"]
    finally:
        first.close()

    second = DeadLetterQueue(storage_path=path)
    try:
        NeuroBusDLQIntegration(second).setup_replay_to_bus(publisher)
        assert second.replay(entry_id) == (True, "")
        assert [row["action"] for row in second.get_audit_history(entry_id)] == [
            "enqueued",
            "replay_recorded",
        ]
    finally:
        second.close()

    third = DeadLetterQueue(storage_path=path)
    try:
        assert third.replay(entry_id) == (False, "already_replayed")
        assert third.dequeue(entry_id).original_event.metadata.event_id == event.metadata.event_id
        assert publisher.seen == [event.metadata.event_id, event.metadata.event_id]
    finally:
        third.close()


@pytest.mark.parametrize("persistent", [False, True])
def test_gradual_replay_does_not_retry_rejected_cohort_in_later_stage(
    tmp_path, persistent: bool
) -> None:
    path = str(tmp_path / "gradual.sqlite3") if persistent else None
    dlq = DeadLetterQueue(storage_path=path)
    try:
        for _ in range(4):
            dlq.enqueue(
                NeuroEvent(event_type="test.gradual", payload={}),
                DeadLetterReason.TIMEOUT,
                "first failure",
                0,
            )
        candidates = dlq._get_replay_candidates()
        events = [dlq.dequeue(entry_id).original_event.metadata.event_id for entry_id in candidates]
        rejected = set(events[:2])
        seen: list[str] = []

        def publish(event: NeuroEvent) -> bool:
            event_id = event.metadata.event_id
            seen.append(event_id)
            return event_id not in rejected

        dlq.on_replay(publish)
        report = dlq.replay_gradual(stages=[0.5, 1.0], stage_interval=0.0)

        assert seen == events
        assert [stage["target"] for stage in report["stages_executed"]] == [2, 2]
        assert report["replayed"] == 2
        assert not report["paused"]
        assert dlq.get_stats()["replayed"] == 2
        for index, entry_id in enumerate(candidates):
            entry = dlq.dequeue(entry_id)
            assert entry is not None
            assert dlq._deduplicator.is_replayed(entry_id, entry.retry_count) == (index >= 2)

        # A proven rejection can still be replayed explicitly after recovery.
        rejected.clear()
        assert dlq.replay(candidates[0]) == (True, "")
        assert seen == [*events, events[0]]
        assert dlq.get_stats()["replayed"] == 3
        assert dlq.replay(candidates[0]) == (False, "already_replayed")
    finally:
        dlq.close()


@pytest.mark.parametrize("persistent", [False, True])
def test_replay_without_publisher_preserves_original_for_later_delivery(tmp_path, persistent):
    path = str(tmp_path / "no-publisher.sqlite3") if persistent else None
    dlq = DeadLetterQueue(storage_path=path)
    try:
        event = NeuroEvent(event_type="test.no_publisher", payload={})
        entry_id = dlq.enqueue(event, DeadLetterReason.TIMEOUT, "first failure", 0)

        assert dlq.replay(entry_id) == (False, "replay_publisher_unavailable")
        assert dlq.replay_all(rate_limit_qps=0) == 0
        assert list(dlq.replay_with_progress(rate_limit_qps=0)) == [(0, 1, entry_id)]
        assert dlq.replay_gradual(stages=[1.0], stage_interval=0)["replayed"] == 0
        assert dlq.get_stats()["replayed"] == 0
        assert not dlq._deduplicator.is_replayed(entry_id, 0)

        if persistent:
            assert [row["action"] for row in dlq.get_audit_history(entry_id)] == ["enqueued"]
            dlq.close()
            dlq = DeadLetterQueue(storage_path=path)

        original = dlq.dequeue(entry_id)
        assert original is not None
        assert original.original_event.metadata.event_id == event.metadata.event_id
        seen = []
        dlq.on_replay(lambda incoming: seen.append(incoming.metadata.event_id))
        assert dlq.replay(entry_id) == (True, "")
        assert dlq.replay(entry_id) == (False, "already_replayed")
        assert seen == [event.metadata.event_id]
        assert dlq.get_stats()["replayed"] == 1
        if persistent:
            assert [row["action"] for row in dlq.get_audit_history(entry_id)] == [
                "enqueued",
                "replay_recorded",
            ]
    finally:
        dlq.close()


@pytest.mark.parametrize("persistent", [False, True])
@pytest.mark.parametrize(
    ("method", "kwargs", "message"),
    [
        ("replay_all", {"batch_size": 0}, "batch_size"),
        ("replay_with_progress", {"batch_size": 0}, "batch_size"),
        ("replay_all", {"batch_size": -1}, "batch_size"),
        ("replay_gradual", {"stages": [-0.25]}, "stages"),
        ("replay_gradual", {"stages": [0.5, float("nan")]}, "stages"),
        ("replay_gradual", {"stages": [0.5, 0.25, 1.0]}, "stages"),
        ("replay_gradual", {"stages": [0.5, 1.0], "stage_interval": -1}, "stage_interval"),
        (
            "replay_gradual",
            {"stages": [0.5, 1.0], "stage_interval": float("inf")},
            "stage_interval",
        ),
    ],
)
def test_invalid_schedule_rejected_before_any_publication(
    tmp_path, persistent, method, kwargs, message
):
    path = str(tmp_path / "schedule.sqlite3") if persistent else None
    dlq = DeadLetterQueue(storage_path=path)
    seen = []
    events = {}
    try:
        for _ in range(4):
            event = NeuroEvent(event_type="test.invalid_schedule", payload={})
            entry_id = dlq.enqueue(event, DeadLetterReason.TIMEOUT, "failure", 0)
            events[entry_id] = event.metadata.event_id

        dlq.on_replay(lambda incoming: seen.append(incoming.metadata.event_id))
        with pytest.raises(ValueError, match=message):
            result = getattr(dlq, method)(**kwargs)
            if method == "replay_with_progress":
                list(result)
        assert seen == []
        assert dlq.get_stats()["replayed"] == 0

        if persistent:
            dlq.close()
            dlq = DeadLetterQueue(storage_path=path)
            dlq.on_replay(lambda incoming: seen.append(incoming.metadata.event_id))

        for entry_id, event_id in events.items():
            entry = dlq.dequeue(entry_id)
            assert entry is not None
            assert entry.original_event.metadata.event_id == event_id
            assert not dlq._deduplicator.is_replayed(entry_id, entry.retry_count)
            if persistent:
                assert [row["action"] for row in dlq.get_audit_history(entry_id)] == ["enqueued"]

        assert dlq.replay_all(rate_limit_qps=0, batch_size=2) == 4
        assert sorted(seen) == sorted(events.values())
        assert dlq.get_stats()["replayed"] == 4
        for entry_id in events:
            assert dlq.replay(entry_id) == (False, "already_replayed")
    finally:
        dlq.close()


def test_replay_reads_durable_receipt_after_cache_expiry_and_restart(tmp_path):
    import sqlite3

    path = str(tmp_path / "retained.sqlite3")
    event = NeuroEvent("test.retained", {"task_id": "task-81"})
    calls = []
    first = DeadLetterQueue(storage_path=path)
    try:
        entry_id = first.enqueue(event, DeadLetterReason.TIMEOUT, "error", 0)
        first.on_replay(lambda item: calls.append(item.metadata.event_id))
        assert first.replay(entry_id) == (True, "")
    finally:
        first.close()

    with sqlite3.connect(path) as db:
        db.execute("UPDATE neuro_dlq_replay_log SET expires_at = '2000-01-01'")
    queue = DeadLetterQueue(storage_path=path)
    try:
        assert queue._deduplicator.cleanup_expired() == 1
    finally:
        queue.close()
    queue = DeadLetterQueue(storage_path=path)
    try:
        queue.on_replay(lambda item: calls.append(item.metadata.event_id))
        assert queue.replay(entry_id) == (False, "already_replayed")
        assert calls == [event.metadata.event_id]
        assert queue.dequeue(entry_id).original_event.to_dict() == event.to_dict()
        assert [row["action"] for row in queue.get_audit_history(entry_id)] == [
            "enqueued", "replay_recorded",
        ]
    finally:
        queue.close()
