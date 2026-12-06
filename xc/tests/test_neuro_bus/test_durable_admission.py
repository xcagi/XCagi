"""Durable admission is independent of volatile queue acceptance."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.neuro_bus.bus import NeuroBus
from app.neuro_bus.deduplicator import EventDeduplicator
from app.neuro_bus.event_store import EventStore, EventStoreMode, InvalidEventError
from app.neuro_bus.events.events_base import NeuroEvent


@pytest.fixture
def bus(monkeypatch):
    monkeypatch.setenv("FHD_ENV", "test")
    for flag in (
        "SLA_LOG",
        "RETRY",
        "RATE_LIMIT",
        "CIRCUIT",
        "LIFELINE",
        "TRACE",
        "DLQ_AUTO",
        "REDIS_PUBSUB",
        "DEDUP",
    ):
        monkeypatch.setenv(f"XCAGI_NEURO_BUS_{flag}", "0")
    monkeypatch.setenv("XCAGI_NEURO_BUS_REDIS_TRANSPORT", "")
    return NeuroBus()


def _event():
    return NeuroEvent("test.admission", {"tenant_id": "t1", "value": 17})


def test_commit_is_visible_to_an_independent_connection_before_queue(bus, tmp_path, monkeypatch):
    path = str(tmp_path / "events.sqlite")
    store = EventStore(EventStoreMode.SQLITE, path)
    event = _event()
    calls = []

    def enqueue(stored, *, _preserve_queue_identity):
        assert _preserve_queue_identity is True
        reader = EventStore(EventStoreMode.SQLITE, path)
        try:
            actual = reader.get_admitted_event(event.metadata.event_id)
            assert actual is not None
            assert actual.to_dict() == event.to_dict() == stored.to_dict()
            calls.append(stored.metadata.event_id)
            return True
        finally:
            reader.close()

    monkeypatch.setattr(bus, "publish", enqueue)
    try:
        receipt = bus.publish_reliable(event, event_store=store)
        assert receipt.newly_admitted and receipt.queued is True
        assert receipt.event_id == event.metadata.event_id
        assert len(receipt.event_sha256) == 64
        again = bus.publish_reliable(event, event_store=store)
        assert not again.newly_admitted and again.queued is None
        assert again.admitted_at == receipt.admitted_at
        assert again.event_sha256 == receipt.event_sha256
        assert calls == [receipt.event_id]
    finally:
        store.close()


def test_queue_refusal_preserves_original_receipt_across_reopen(bus, tmp_path):
    path = str(tmp_path / "events.sqlite")
    event = _event()
    store = EventStore(EventStoreMode.SQLITE, path)
    try:
        # The real bus has not started; its local queue rejects the event.
        receipt = bus.publish_reliable(event, event_store=store)
        assert receipt.newly_admitted and receipt.queued is False
    finally:
        store.close()
    reader = EventStore(EventStoreMode.SQLITE, path)
    try:
        stored = reader.get_admitted_event(receipt.event_id)
        assert stored is not None and stored.to_dict() == event.to_dict()
        duplicate = bus.publish_reliable(stored, event_store=reader)
        assert not duplicate.newly_admitted and duplicate.queued is None
        assert duplicate.admitted_at == receipt.admitted_at
        stored.payload["value"] = 99
        with pytest.raises(InvalidEventError, match="identity conflict"):
            bus.publish_reliable(stored, event_store=reader)
    finally:
        reader.close()


@pytest.mark.parametrize("mode", [EventStoreMode.MEMORY, EventStoreMode.SQLITE])
def test_memory_store_never_acknowledges_reliable_admission(bus, mode, monkeypatch):
    store = EventStore(mode, ":memory:" if mode == EventStoreMode.SQLITE else None)
    calls = []
    monkeypatch.setattr(bus, "publish", lambda event, **_: calls.append(event))
    try:
        with pytest.raises(RuntimeError, match="file-backed|in-memory"):
            bus.publish_reliable(_event(), event_store=store)
        assert calls == []
    finally:
        store.close()


def test_insert_failure_does_not_dispatch_or_persist(bus, tmp_path, monkeypatch):
    store = EventStore(EventStoreMode.SQLITE, str(tmp_path / "events.sqlite"))
    event = _event()
    calls = []
    monkeypatch.setattr(bus, "publish", lambda event, **_: calls.append(event))
    try:
        assert store._conn is not None
        store._conn.execute(
            """CREATE TRIGGER reject_admission BEFORE INSERT ON neuro_admissions
            BEGIN SELECT RAISE(ABORT, 'fixture failure'); END"""
        ).close()
        with pytest.raises(sqlite3.IntegrityError, match="fixture failure"):
            bus.publish_reliable(event, event_store=store)
        assert calls == []
        assert store.get_admitted_event(event.metadata.event_id) is None
        store._conn.execute("DROP TRIGGER reject_admission").close()
        monkeypatch.setattr(bus, "publish", lambda _, **kwargs: True)
        assert bus.publish_reliable(event, event_store=store).newly_admitted
    finally:
        store.close()


def test_concurrent_instances_commit_one_admission(tmp_path):
    path = str(tmp_path / "events.sqlite")
    event = _event()
    first = EventStore(EventStoreMode.SQLITE, path)
    second = EventStore(EventStoreMode.SQLITE, path)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            receipts = list(pool.map(lambda store: store.admit(event), (first, second)))
        assert sum(receipt.newly_admitted for receipt in receipts) == 1
        assert receipts[0].admitted_at == receipts[1].admitted_at
        assert receipts[0].event_sha256 == receipts[1].event_sha256
        assert first.get_admitted_event(event.metadata.event_id) is not None
        assert second.get_admitted_event(event.metadata.event_id) is not None
    finally:
        first.close()
        second.close()


def test_ordinary_event_retention_does_not_trim_or_replay_admission(tmp_path):
    store = EventStore(EventStoreMode.SQLITE, str(tmp_path / "events.sqlite"), max_events=1)
    try:
        event = _event()
        receipt = store.admit(event)
        store.append(NeuroEvent("ordinary.first", {}))
        store.append(NeuroEvent("ordinary.second", {}))
        assert store.get_admitted_event(receipt.event_id) is not None
        assert all(record.event.metadata.event_id != receipt.event_id for record in store.get_all())
    finally:
        store.close()


def test_commit_failure_rolls_back_before_queue(bus, tmp_path, monkeypatch):
    store = EventStore(EventStoreMode.SQLITE, str(tmp_path / "events.sqlite"))
    event = _event()
    calls = []
    monkeypatch.setattr(bus, "publish", lambda event, **_: calls.append(event))
    try:
        connection = store._conn
        assert connection is not None
        connection.execute("PRAGMA foreign_keys=ON").close()
        connection.execute("CREATE TABLE fixture_parent (id TEXT PRIMARY KEY)").close()
        connection.execute(
            """CREATE TABLE fixture_child (
                id TEXT REFERENCES fixture_parent(id) DEFERRABLE INITIALLY DEFERRED
            )"""
        ).close()
        connection.execute(
            """CREATE TRIGGER fail_at_commit AFTER INSERT ON neuro_admissions
               BEGIN INSERT INTO fixture_child VALUES ('missing'); END"""
        ).close()
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            bus.publish_reliable(event, event_store=store)
        assert calls == []
        assert store.get_admitted_event(event.metadata.event_id) is None
        assert not connection.in_transaction
    finally:
        store.close()


@pytest.mark.asyncio
async def test_reliable_publish_does_not_remint_a_queued_event(bus, tmp_path):
    store = EventStore(EventStoreMode.SQLITE, str(tmp_path / "events.sqlite"))
    event = _event()
    original_id = event.metadata.event_id
    await bus.start()
    try:
        assert bus.publish(event)
        receipt = bus.publish_reliable(event, event_store=store)
        assert receipt.event_id == original_id
        assert receipt.queued is False
        assert bus._event_queue.size() == 1
        assert store.get_admitted_event(original_id) is not None
    finally:
        await bus.stop()
        store.close()


@pytest.mark.asyncio
async def test_full_local_queue_does_not_erase_durable_admission(bus, tmp_path):
    limited = NeuroBus(max_queue_size=1)
    store = EventStore(EventStoreMode.SQLITE, str(tmp_path / "events.sqlite"))
    await limited.start()
    try:
        assert limited.publish(_event())
        receipt = limited.publish_reliable(_event(), event_store=store)
        assert receipt.queued is False
        assert limited._event_queue.size() == 1
        assert store.get_admitted_event(receipt.event_id) is not None
    finally:
        await limited.stop()
        store.close()


def test_legacy_intent_receipt_round_trip_keeps_record_and_isolates_requests(tmp_path):
    path = str(tmp_path / "legacy-intent.sqlite")
    events = [
        NeuroEvent(
            "intent.process",
            {"text": "same", "user_id": "u1", "context": {"tenant_id": tenant}},
        )
        for tenant in ("tenant-a", "tenant-b")
    ]
    # Emulate records written before request-specific intent deduplication.
    for event in events:
        event.metadata.dedup_key = "historical-collision"
    snapshots = [event.to_dict() for event in events]
    writer = EventStore(EventStoreMode.SQLITE, path)
    try:
        receipts = [writer.admit(event) for event in events]
    finally:
        writer.close()

    reader = EventStore(EventStoreMode.SQLITE, path)
    try:
        restored = [reader.get_admitted_event(receipt.event_id) for receipt in receipts]
        assert all(event is not None for event in restored)
        dedup = EventDeduplicator()
        for event, snapshot, receipt in zip(restored, snapshots, receipts, strict=True):
            assert event is not None
            assert event.to_dict() == snapshot
            duplicate = reader.admit(event)
            assert not duplicate.newly_admitted
            assert duplicate.event_sha256 == receipt.event_sha256
            assert duplicate.admitted_at == receipt.admitted_at
            assert dedup.mark_processing(event)
            dedup.mark_processed(event, result=receipt.event_id)
            replayed = NeuroEvent.from_dict(snapshot, preserve_queue_identity=True)
            assert not dedup.mark_processing(replayed)
            assert dedup.get_result(replayed) == receipt.event_id

        first, second = restored
        assert first is not None and second is not None
        assert first.get_dedup_key() != second.get_dedup_key()
        key = first.get_dedup_key()
        first.payload["text"] = "handler-local mutation"
        assert first.get_dedup_key() == key
        first.remint_queue_identity()
        assert first.get_dedup_key() == first.metadata.dedup_key != key
    finally:
        reader.close()
