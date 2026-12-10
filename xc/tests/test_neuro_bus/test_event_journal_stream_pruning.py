"""Regression tests for pruning empty stream indexes on EventStore memory eviction (#2207)."""

from __future__ import annotations

from app.neuro_bus.event_store import EventStore, EventStoreMode
from app.neuro_bus.events.events_base import EventMetadata, EventPriority, NeuroEvent


def _make_event(idx: int, event_type: str = "order.created") -> NeuroEvent:
    return NeuroEvent(
        event_type=event_type,
        payload={"idx": idx},
        metadata=EventMetadata(event_id=f"evt-{event_type}-{idx}", source="test", trace_id="t1"),
        priority=EventPriority.NORMAL,
    )


def test_memory_eviction_and_trim_prune_empty_stream_keys_and_preserve_snapshots():
    store = EventStore(mode=EventStoreMode.MEMORY, max_events=200)
    # Save an independent snapshot on stream-0 to confirm eviction never deletes snapshots.
    store.save_snapshot("order:0", {"status": "archived"}, sequence_number=1)

    for i in range(500):
        store.append(_make_event(i), stream_id=f"order:{i}")

    store.trim_memory(50)

    assert len(store._state.events) == 50
    assert len(store._state.streams) == 50
    assert all(len(ids) > 0 for ids in store._state.streams.values())
    assert "order:0" not in store._state.streams

    # Snapshot for evicted stream remains intact.
    snapshot = store.get_snapshot("order:0")
    assert snapshot is not None
    assert snapshot.state == {"status": "archived"}

    # Re-appending to an evicted stream works cleanly.
    store.append(_make_event(0, "order.reopened"), stream_id="order:0")
    assert len(store._state.streams["order:0"]) == 1
