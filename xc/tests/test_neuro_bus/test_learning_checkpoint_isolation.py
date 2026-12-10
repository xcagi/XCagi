"""A single damaged checkpoint must not monopolize a durable learning tick."""

import time

import pytest

from app.db.models.neuro_event_log import NeuroEventLog
from app.db.models.task_lifecycle import TaskLifecycleIdempotency, TaskLifecycleRecord
from app.infrastructure import neuro_learning as storage
from app.neuro_bus.routing import learning_consumer as consumer
from tests.fixtures.task_admission import admission_sessions as admission_sessions
from tests.test_neuro_bus.test_learning_sql_recovery import observation


@pytest.fixture
def store(admission_sessions, monkeypatch):
    with admission_sessions() as db:
        for model in (NeuroEventLog, TaskLifecycleIdempotency, TaskLifecycleRecord):
            model.__table__.create(db.get_bind())
    store = storage.LearningStore(admission_sessions)
    monkeypatch.setattr(consumer, "get_learning_store", lambda: store)
    return store


def seed(store, seq, body):
    with store.transaction() as db:
        scope = store.append(observation(seq, tenant_id=str(seq + 1)), session=db, attested=True)[
            "scope"
        ]
        db.add(
            TaskLifecycleRecord(
                module=storage.STATE_MODULE, tenant_id=scope, task_id="routing", body_json=body
            )
        )
    return scope


def read(store, scope):
    with store.transaction() as db:
        return db.get(TaskLifecycleRecord, (storage.STATE_MODULE, scope, "routing")).body_json


def test_corruption_does_not_take_slots_or_advance_unknown_cursors(store):
    bad = [
        "[]",
        "null",
        "false",
        '"wrong"',
        "42",
        '{"offset":-1}',
        '{"lease_until":1e400}',
        '{"lease_until":true}',
        '{"last_observed":[]}',
        '{"offset":"1"}',
        '{"evaluation_offset":1.5}',
        '{"window":[null]}',
        '{"window":[{"event_id":[]}]}',
        '{"candidate":{"source_manifest":[null]}}',
        '{"candidate":{"canary_evaluation":1}}',
        '{"candidate":{"source_manifest":null}}',
        '{"candidate":{"stage":"shadow"}}',
        '{"candidate":{"stage":"shadow","version":"v","source_manifest":[]}}',
        '{"active_policy":{"evaluation_source_manifest":[true]}}',
        '{"replanning_evolution":{"source_manifest":"xx"}}',
        '{"last_observed":-1}',
        '{"lease_token":[]}',
        '{"offset":9223372036854775808}',
        '{"offset":0,"offset":1}',
        '{"offset":',
    ]
    corrupt = {seed(store, i, value): value for i, value in enumerate(bad)}
    lease = storage.canonical({"lease_until": time.time() + 600, "lease_token": "owner"})
    busy = seed(store, 90, lease)
    good = seed(store, 91, '{"offset":0,"last_observed":1}')
    for _ in range(2):
        with store.transaction() as db:
            engine = db.get_bind()
        engine.dispose()
        reopened = storage.LearningStore(store._factory)
        assert reopened.scopes(limit=1) == [good]
        result = consumer.consume_learning_feedback()
        assert result["reason"] == "invalid_learning_checkpoint"
        assert result["status"] == "degraded"
        assert len([r for r in result["scopes"] if r.get("error")]) in range(1, 6)
        assert any(r["scope"] == good and r["offset"] > 0 for r in result["scopes"])
        state = reopened.state(good)
        assert state["evaluation_offset"] == state["offset"] > 0
        assert reopened.claim(busy) is None and read(store, busy) == lease
        for scope, original in corrupt.items():
            with pytest.raises(storage.InvalidLearningCheckpoint):
                reopened.claim(scope)
            assert read(store, scope) == original


def test_checkpoint_changes_between_discovery_and_claim(store, monkeypatch):
    bad = seed(store, 11, "{}")
    good = seed(store, 12, "{}")
    monkeypatch.setattr(store, "scopes", lambda **kwargs: [bad, good])
    with store.transaction() as db:
        db.get(TaskLifecycleRecord, (storage.STATE_MODULE, bad, "routing")).body_json = "null"
    result = consumer.consume_learning_feedback()
    assert result["scopes"][0]["reason"] == "invalid_learning_checkpoint"
    assert result["scopes"][1]["offset"] > 0
    assert read(store, bad) == "null"
    with pytest.raises(storage.InvalidLearningCheckpoint):
        store.checkpoint(bad, "t", {}, release=True)
    assert read(store, bad) == "null"
    monkeypatch.setattr(store, "claim", lambda *_: (_ for _ in ()).throw(AttributeError("bug")))
    with pytest.raises(AttributeError, match="bug"):
        consumer.consume_learning_feedback()


def test_manifest_only_snapshot_cannot_enter_evaluation_with_current_sources(store):
    scope = seed(store, 25, "{}")
    sample = store.samples(scope, 0)[0]
    token, state = store.claim(scope)
    state["candidate"] = {
        "version": "source-only",
        "stage": "shadow",
        "source_manifest": [{"event_id": sample["event_id"]}],
    }
    store.checkpoint(scope, token, state, release=True)
    result = consumer.consume_learning_feedback()
    assert not result["updated"]
    restored = store.state(scope)
    assert restored["offset"] == restored["evaluation_offset"] == sample["sequence"]
    assert restored["candidate"]["source_manifest"] == state["candidate"]["source_manifest"]
    assert restored["candidate"]["stage"] == "invalidated"
    assert restored["candidate"]["acceptance"] == "BLOCKED"
    assert restored["candidate"]["acceptance_reason"] == "incomplete_shadow_evidence"
    assert not restored.get("active_policy")
