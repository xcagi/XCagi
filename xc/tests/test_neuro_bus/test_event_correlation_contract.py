"""Business correlation is independent of queue identity and trace identity."""
from unittest.mock import Mock

import pytest

from app.neuro_bus.domains.ai_service_domain import AIServiceNeuroDomain
from app.neuro_bus.domains.product_domain_handlers import ProductDomainHandlers
from app.neuro_bus.event_store import EventStore, EventStoreMode
from app.neuro_bus.events.events_base import EventMetadata, NeuroEvent
from app.neuro_bus.events.product_events import ProductUpdatedEvent


def test_root_child_grandchild_and_remint():
    root = NeuroEvent("root", {}).with_trace("trace")
    child = NeuroEvent("child", {}, metadata=root.metadata.child())
    grandchild = NeuroEvent("grandchild", {}, metadata=child.metadata.child())
    assert root.metadata.correlation_id == root.metadata.event_id
    assert child.metadata.correlation_id == grandchild.metadata.correlation_id == root.metadata.event_id
    assert child.metadata.causation_id == root.metadata.event_id
    assert grandchild.metadata.causation_id == child.metadata.event_id
    assert grandchild.metadata.trace_id == "trace"
    assert child.metadata.parent_span_id == root.metadata.span_id
    assert len({root.metadata.event_id, child.metadata.event_id, grandchild.metadata.event_id}) == 3
    replayed = NeuroEvent.from_dict(grandchild.to_dict(), preserve_queue_identity=True)
    assert replayed.to_dict() == grandchild.to_dict()
    replayed.remint_queue_identity()
    assert replayed.metadata.event_id != grandchild.metadata.event_id
    assert replayed.metadata.correlation_id == root.metadata.event_id
    assert replayed.metadata.causation_id == child.metadata.event_id


def test_legacy_missing_correlation_not_fabricated():
    legacy = NeuroEvent(
        "legacy", {},
        metadata=EventMetadata(event_id="old", trace_id="technical"),
        preserve_queue_identity=True,
    )
    snapshot = legacy.to_dict()
    assert "causation_id" not in snapshot["metadata"]
    restored = NeuroEvent.from_dict(snapshot, preserve_queue_identity=True)
    assert restored.to_dict() == snapshot
    store = EventStore()
    store.append(restored)
    record = store.get_audit_log()[0]
    assert record["correlation_id"] is None
    assert record["trace_id"] == "technical"


def test_ai_lifecycle_uses_one_correlation():
    bus = Mock()
    domain = AIServiceNeuroDomain(bus=bus)
    domain.emit_ai_requested("request-1", "model", 5, "user")
    domain.emit_ai_completed("request-1", "model", 1.0, 10, run_id="run")
    domain.emit_ai_failed("request-1", "model", "error")
    domain.emit_ai_requested("request-2", "model", 5, "user")
    events = [call.args[0] for call in bus.publish.call_args_list]
    assert [event.metadata.correlation_id for event in events] == [
        "request-1", "request-1", "request-1", "request-2",
    ]
    assert len({event.metadata.event_id for event in events}) == 4


@pytest.mark.asyncio
async def test_real_product_handler_preserves_parent_correlation():
    bus = Mock()
    event = ProductUpdatedEvent(
        payload={"product_id": "p1", "changed_fields": ["price"], "old_price": 1, "price": 2},
        metadata=EventMetadata(correlation_id="business-1", trace_id="technical-1"),
    )
    outcome = await ProductDomainHandlers(bus).handle_product_updated(event)
    assert outcome["success"]
    children = [call.args[0] for call in bus.publish.call_args_list]
    assert len(children) == 2
    for child in children:
        assert child.metadata.correlation_id == "business-1"
        assert child.metadata.causation_id == event.metadata.event_id
        assert child.metadata.trace_id == "technical-1"
    assert children[0].metadata.event_id != children[1].metadata.event_id


def test_audit_and_export_separate_business_and_trace():
    root = NeuroEvent("root", {}, metadata=EventMetadata(correlation_id="business", trace_id="trace"))
    child = NeuroEvent("child", {}, metadata=root.metadata.child())
    store = EventStore()
    stored_id = store.append(child)
    stored = store.get(stored_id)
    assert stored is not None
    for row in (store.get_audit_log()[0], stored.to_dict()["event"]):
        assert row["correlation_id"] == "business"
        assert row["trace_id"] == "trace"
        assert row["causation_id"] == root.metadata.event_id
        assert row["parent_span_id"] == root.metadata.span_id


def test_sqlite_reopen_and_replay_preserve_correlation(tmp_path):
    path = str(tmp_path / "correlation.sqlite")
    root = NeuroEvent("root", {}).with_trace("trace")
    child = NeuroEvent("child", {}, metadata=root.metadata.child())
    store = EventStore(EventStoreMode.SQLITE, path)
    try:
        store.append(root, stream_id="test-chain")
        store.append(child, stream_id="test-chain")
        receipt = store.admit(child)
        assert receipt.newly_admitted
    finally:
        store.close()
    reopened = EventStore(EventStoreMode.SQLITE, path)
    try:
        readback = reopened.get_admitted_event(receipt.event_id)
        assert readback is not None
        assert readback.to_dict() == child.to_dict()
        replayed = []
        result = reopened.replay_stream("test-chain", callback=replayed.append)
        assert result["applied_events"] == 2
        assert [event.to_dict() for event in replayed] == [root.to_dict(), child.to_dict()]
        duplicate = reopened.admit(readback)
        assert not duplicate.newly_admitted
        assert duplicate.event_sha256 == receipt.event_sha256
    finally:
        reopened.close()
