"""Replay needs evidence of the entire original history before releasing its first row."""

import uuid

import pytest

from app.application import chat_stream_replay as replay
from tests.test_neurobus_streams_lifecycle import redis_client as redis_client


@pytest.mark.parametrize("binary", [False, True])
def test_legacy_history_requires_both_ordinals_and_the_generated_tail(binary):
    def value(text):
        return text.encode() if binary else text

    key = value("replay_n")
    info = {
        "length": 3,
        "first-entry": (value("1-0"), {key: value("1")}),
        "last-entry": (value("3-0"), {key: value("3")}),
        "last-generated-id": value("3-0"),
    }
    assert replay._complete_stream(info)
    assert not replay._complete_stream({**info, "length": 2})
    assert not replay._complete_stream({**info, "first-entry": (value("1-0"), {})})
    assert not replay._complete_stream({**info, "last-entry": (value("3-0"), {})})
    assert not replay._complete_stream({**info, "last-generated-id": value("4-0")})
    assert not replay._complete_stream({**info, "entries-added": 4})


@pytest.mark.parametrize("damage", ["prefix", "middle", "tail", "trim", "empty"])
def test_history_loss_cannot_be_hidden_by_a_later_append(redis_client, monkeypatch, damage):
    prefix, turn = "replay-history-test:", uuid.uuid4().hex
    monkeypatch.setattr(replay, "_backend", lambda: (redis_client, prefix, True))
    keys = replay._redis_keys(replay.scope_key(turn, "7", "2"), prefix)
    scope = {"owner": "7", "tenant": "2"}
    assert replay.claim_runner(turn, **scope)
    try:
        ids = [replay.append(turn, {"text": str(i)}, **scope) for i in range(3)]
        rows = replay.events_after(turn, **scope)
        assert [row["seq"] for row in rows] == ids
        assert rows[0]["payload"] == {"text": "0"}
        if damage == "empty":
            redis_client.xdel(keys[0], *ids)
        elif damage == "trim":
            redis_client.xtrim(keys[0], maxlen=2, approximate=False)
        else:
            redis_client.xdel(keys[0], ids[{"prefix": 0, "middle": 1, "tail": 2}[damage]])
        if damage != "empty":
            with pytest.raises(replay.ReplayBackendUnavailable):
                replay.events_after(turn, limit=1, **scope)
        replay.append(turn, {"type": "done"}, **scope)
        with pytest.raises(replay.ReplayBackendUnavailable):
            replay.events_after(turn, limit=1, **scope)
    finally:
        replay.release_runner(turn, **scope)
        redis_client.delete(*keys)


def test_unmarked_history_needs_native_totals_even_after_a_new_write(redis_client, monkeypatch):
    prefix, turn = "replay-legacy-test:", uuid.uuid4().hex
    monkeypatch.setattr(replay, "_backend", lambda: (redis_client, prefix, True))
    keys = replay._redis_keys(replay.scope_key(turn, "7", "2"), prefix)
    scope = {"owner": "7", "tenant": "2"}
    assert replay.claim_runner(turn, **scope)
    try:
        redis_client.xadd(keys[0], {"payload": '{"type":"token"}'})
        native = "entries-added" in redis_client.xinfo_stream(keys[0])
        for appended in (False, True):
            if appended:
                replay.append(turn, {"type": "done"}, **scope)
            if native:
                assert len(replay.events_after(turn, **scope)) == 1 + int(appended)
            else:
                with pytest.raises(replay.ReplayBackendUnavailable):
                    replay.events_after(turn, **scope)
    finally:
        replay.release_runner(turn, **scope)
        redis_client.delete(*keys)


@pytest.mark.parametrize("position", [2, 3])
@pytest.mark.parametrize("payload", [None, "", "{", "[]", "null", "42"])
def test_corrupt_payload_cannot_be_hidden_by_terminal(redis_client, monkeypatch, position, payload):
    prefix, turn = "replay-payload-test:", uuid.uuid4().hex
    monkeypatch.setattr(replay, "_backend", lambda: (redis_client, prefix, True))
    scope = {"owner": "7", "tenant": "2"}
    keys = replay._redis_keys(replay.scope_key(turn, "7", "2"), prefix)
    try:
        ids = []
        for number, body in enumerate(
            ['{"type":"stream_scope"}', '{"type":"token"}', '{"type":"done"}'], 1
        ):
            fields = {"replay_n": str(number)}
            value = payload if number == position else body
            if value is not None:
                fields["payload"] = value
            ids.append(redis_client.xadd(keys[0], fields))
        ids = [value.decode() if isinstance(value, bytes) else value for value in ids]
        original = redis_client.xrange(keys[0])
        assert replay.events_after(turn, limit=1, **scope)[0]["seq"] == ids[0]
        with pytest.raises(replay.ReplayBackendUnavailable, match="回放事件内容损坏"):
            replay.events_after(turn, ids[0], **scope)
        with pytest.raises(replay.ReplayBackendUnavailable, match="回放事件内容损坏"):
            replay.events_after(turn, ids[position - 1], **scope)
        assert redis_client.xrange(keys[0]) == original
    finally:
        redis_client.delete(*keys)


def test_valid_empty_object_is_not_a_missing_payload(redis_client, monkeypatch):
    prefix, turn = "replay-payload-test:", uuid.uuid4().hex
    monkeypatch.setattr(replay, "_backend", lambda: (redis_client, prefix, True))
    scope = {"owner": "7", "tenant": "2"}
    keys = replay._redis_keys(replay.scope_key(turn, "7", "2"), prefix)
    try:
        redis_client.xadd(keys[0], {"replay_n": "1", "payload": "{}"})
        redis_client.xadd(keys[0], {"replay_n": "2", "payload": '{"type":"done"}'})
        rows = replay.events_after(turn, **scope)
        assert [row["payload"] for row in rows] == [{}, {"type": "done"}]
        assert replay.events_after(turn, rows[-1]["seq"], **scope) == []
    finally:
        redis_client.delete(*keys)
