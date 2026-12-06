"""Native lifecycle facts must commit before host text and progress projections."""

from __future__ import annotations

import asyncio
import copy

import pytest

from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.fixtures.xiaox_runtime import Store, Transport, completed, event
from tests.fixtures.xiaox_runtime import setup_runtime as setup_runtime


def test_repeated_lifecycle_events_publish_once_and_keep_terminal_item(setup_runtime):
    invoke, _ = setup_runtime
    store = Store(goal_kind="reply")
    start, message, finish = completed("已核对的答复")
    late_start = event(
        "item/started",
        {"item": {"id": "message-one", "type": "agentMessage", "text": ""}},
    )
    events = [start, copy.deepcopy(start), message, copy.deepcopy(message), late_start, finish]
    published = []
    result = asyncio.run(
        invoke(store, Transport(store, events), completion_mode="reply", on_event=published.append)
    )

    assert result["ok"] is True and result["output"] == "已核对的答复"
    assert [row["method"] for row in published] == [
        "turn/started",
        "item/completed",
        "turn/completed",
    ]
    native_events = [
        row
        for row in store.run.events
        if row.event_type
        in {
            "runtime.xiaox.turn.started",
            "runtime.xiaox.item.completed",
            "runtime.xiaox.turn.completed",
        }
    ]
    assert len(native_events) == 3
    assert len(result["trajectory"]) == 3
    assert all(
        row["turn_id"] == "turn-one" and row["host_attempt"] == 1 for row in result["trajectory"]
    )
    assert "已核对的答复" not in repr(native_events)


def test_conflicting_item_completion_cannot_replace_original_candidate(setup_runtime):
    invoke, _ = setup_runtime
    store = Store(goal_kind="reply")
    start, original, finish = completed("原始答复")
    conflicting = copy.deepcopy(original)
    conflicting["payload"]["item"]["text"] = "另一任务的伪造答复"
    published = []
    result = asyncio.run(
        invoke(
            store,
            Transport(store, [start, original, conflicting, finish]),
            completion_mode="reply",
            on_event=published.append,
        )
    )

    assert result["ok"] is False and result["reply_completed"] is False
    assert result["retryable"] is False
    assert result["reconciliation_required"] is True
    assert result["native_failure_code"] == "runtime_event_conflict"
    assert "另一任务的伪造答复" not in result["output"]
    assert [row["method"] for row in published] == ["turn/started", "item/completed"]
    assert (
        len([row for row in store.run.events if row.event_type == "runtime.xiaox.item.completed"])
        == 1
    )
    assert "runtime_goal_verification" not in store.run.metadata


@pytest.mark.parametrize("identity", ["threadId", "turnId", "itemId"])
def test_inner_event_identity_cannot_override_the_authenticated_envelope(setup_runtime, identity):
    invoke, _ = setup_runtime
    store = Store(goal_kind="reply")
    start, message, finish = completed("不能交付的跨身份答复")
    message["payload"][identity] = "foreign"
    result = asyncio.run(
        invoke(store, Transport(store, [start, message, finish]), completion_mode="reply")
    )

    assert result["ok"] is False and result["reply_completed"] is False
    assert not any(row.event_type == "runtime.xiaox.item.completed" for row in store.run.events)
    assert "不能交付的跨身份答复" not in result["output"]
    assert result["retryable"] is False


def test_identical_unsequenced_text_deltas_are_not_mistaken_for_duplicate_events(setup_runtime):
    invoke, _ = setup_runtime
    store = Store(goal_kind="reply")
    start, _, finish = completed()
    delta = event("item/agentMessage/delta", {"delta": "哈"}, item_id="message-one")
    result = asyncio.run(
        invoke(
            store,
            Transport(store, [start, delta, copy.deepcopy(delta), finish]),
            completion_mode="reply",
        )
    )

    assert result["ok"] is True and result["output"] == "哈哈"
    assert len(result["trajectory"]) == 2


def test_missing_native_end_never_publishes_partial_message(setup_runtime):
    invoke, _ = setup_runtime
    store = Store(goal_kind="reply")
    start = completed()[0]
    message = event("item/started", {"item": {"id": "message-one", "type": "agentMessage"}})
    delta = event("item/agentMessage/delta", {"delta": "未核验的部分答复"}, item_id="message-one")
    result = asyncio.run(invoke(store, Transport(store, [start, message, delta]), completion_mode="reply"))
    assert not result["ok"] and not result["reply_completed"]
    assert result["error_code"] == "runtime_event_reconciliation_required"
    assert result["reconciliation_required"] and not result["retryable"]
    assert "未核验的部分答复" not in result["output"]
    assert not any(row.event_type == "runtime.xiaox.turn.completed" for row in store.run.events)
    exit_event = next(row for row in store.run.events if row.event_type == "runtime.xiaox.finished")
    assert exit_event.data["native_terminal_observed"] is False


def test_completed_turn_with_open_message_requires_original_readback(setup_runtime):
    invoke, _ = setup_runtime
    store = Store(goal_kind="reply")
    start, _, finish = completed()
    message = event("item/started", {"item": {"id": "message-one", "type": "agentMessage"}})
    result = asyncio.run(invoke(store, Transport(store, [start, message, finish]), completion_mode="reply"))
    assert not result["ok"] and not result["reply_completed"]
    assert result["error_code"] == "runtime_event_reconciliation_required"
    assert result["reconciliation_required"] and not result["retryable"]
