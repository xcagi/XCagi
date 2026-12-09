from contextlib import nullcontext
from unittest.mock import Mock

import pytest

from app.application.ai_chat import dialogue_memory as m


@pytest.fixture
def turn_lock(monkeypatch):
    lease = Mock()
    data = {"turns": []}
    monkeypatch.setattr(m, "conversation_key", lambda context: "synthetic")
    monkeypatch.setattr(m, "_lock", lambda key: nullcontext())
    monkeypatch.setattr(m, "bind_chat_turn_context", lambda text, context: None)
    monkeypatch.setattr(m, "_read", lambda key, context: data)
    monkeypatch.setattr(m, "_user_turn", lambda data, turn: None)
    monkeypatch.setattr(m, "_assistant_for", lambda data, turn: None)
    monkeypatch.setattr(m, "_turn_is_live", lambda key, turn: False)
    monkeypatch.setattr(m, "_close_abandoned", lambda key, data: None)
    monkeypatch.setattr(m, "_turn_lock", lambda key, turn: lease)
    monkeypatch.setattr(m, "_append_user", Mock())
    monkeypatch.setattr(m, "_write", Mock())
    monkeypatch.setattr(m, "_INFLIGHT", {})
    return lease


def context():
    return {"turn_id": "turn", m._INPUT_FINGERPRINT_KEY: "synthetic"}


@pytest.mark.parametrize("error_type", [OSError, ValueError, KeyboardInterrupt, SystemExit])
def test_failed_write_releases_registered_lease_and_preserves_exception(
    turn_lock, monkeypatch, error_type
):
    error = error_type("synthetic failure")
    monkeypatch.setattr(m, "_write", Mock(side_effect=error))
    with pytest.raises(error_type) as raised:
        m.prepare_chat_turn("message", context())
    assert raised.value is error
    turn_lock.acquire.assert_called_once_with(timeout=0)
    turn_lock.release.assert_called_once_with()
    assert m._INFLIGHT == {}


def test_success_retains_registered_lease_until_settlement(turn_lock):
    assert m.prepare_chat_turn("message", context()) is None
    turn_lock.acquire.assert_called_once_with(timeout=0)
    turn_lock.release.assert_not_called()
    assert {("synthetic", "turn"): turn_lock} == m._INFLIGHT
    m._write.assert_called_once()


@pytest.mark.parametrize("holder", ["canonical", "turn"])
def test_turn_lock_uses_shared_canonical_path_across_processes(tmp_path, monkeypatch, holder):
    import hashlib
    import subprocess
    import sys

    from filelock import FileLock

    monkeypatch.setattr(m, "_memory_dir", lambda: tmp_path)
    key, turn = "synthetic", "same-turn"
    digest = hashlib.sha256(turn.encode()).hexdigest()
    path = tmp_path / f"{key}.{digest}.turn.lock"
    turn_lock = m._turn_lock(key, turn)
    canonical = FileLock(
        str(path), timeout=0, thread_local=False, fallback_to_soft=False, preserve_lock_file=True
    )
    assert turn_lock.lock_file == canonical.lock_file
    lease = canonical if holder == "canonical" else turn_lock
    script = """
import sys
from filelock import FileLock, Timeout
options = {'thread_local': False}
if sys.argv[2] == 'canonical':
    options.update(timeout=0, fallback_to_soft=False, preserve_lock_file=True)
try:
    with FileLock(sys.argv[1], **options).acquire(timeout=0):
        pass
except Timeout:
    sys.exit(10)
"""
    contender = "turn" if holder == "canonical" else "canonical"
    with lease.acquire(timeout=0):
        result = subprocess.run(
            [sys.executable, "-c", script, str(path), contender], timeout=10, check=False
        )
        assert result.returncode == 10
    result = subprocess.run(
        [sys.executable, "-c", script, str(path), contender], timeout=10, check=False
    )
    assert result.returncode == 0


def test_transient_settle_write_failure_releases_lease_and_recovers_save_only(
    tmp_path, monkeypatch
):
    import copy
    import errno

    monkeypatch.setattr(m, "_memory_dir", lambda: tmp_path)
    monkeypatch.setattr(m, "_INFLIGHT", {})
    monkeypatch.setattr(m, "_PENDING_SETTLEMENTS", {})
    monkeypatch.setattr(m, "conversation_key", lambda context: "conv-1952")
    monkeypatch.setattr(m, "bind_chat_turn_context", lambda text, context: None)

    store: dict[str, dict] = {
        "conv-1952": {"turns": [], "receipts": {}, "revision": 1, "active": True}
    }
    fail_writes = {"remaining": 0}

    def fake_read(key, context=None):
        return copy.deepcopy(store[key])

    def fake_write(key, data):
        if fail_writes["remaining"] > 0:
            fail_writes["remaining"] -= 1
            raise OSError(errno.ENOSPC, "No space left on device")
        store[key] = copy.deepcopy(data)

    monkeypatch.setattr(m, "_read", fake_read)
    monkeypatch.setattr(m, "_write", fake_write)

    ctx = {
        "turn_id": "turn-1952",
        m._INPUT_FINGERPRINT_KEY: m._input_fingerprint("hello", {"turn_id": "turn-1952"}),
    }
    assert m.prepare_chat_turn("hello", ctx) is None
    assert m._turn_is_live("conv-1952", "turn-1952") is True

    # Inject a transient ENOSPC during settle_chat_turn (and one more for the first retry).
    fail_writes["remaining"] = 2
    with pytest.raises(OSError) as raised:
        m.settle_chat_turn("hello", ctx, {"response": "done", "run_id": "r1"}, "completed")
    assert raised.value.errno == errno.ENOSPC

    # Execution lease must be released immediately so the turn is not stuck in "processing".
    assert m._turn_is_live("conv-1952", "turn-1952") is False
    assert ("conv-1952", "turn-1952") not in m._INFLIGHT
    assert ("conv-1952", "turn-1952") in m._PENDING_SETTLEMENTS

    # While storage is still failing, retry reports "unknown" (never re-executes, never "processing").
    pending_replay = m.prepare_chat_turn("hello", dict(ctx))
    assert pending_replay is not None
    assert pending_replay["execution_state"] == "unknown"
    assert pending_replay["data"]["replay"] is True

    # Once storage recovers, retry flushes the pending settlement save-only and returns original receipt.
    recovered = m.prepare_chat_turn("hello", dict(ctx))
    assert recovered is not None
    assert recovered["execution_state"] == "completed"
    assert recovered["response"] == "done"
    assert recovered["data"]["replay"] is True
    assert ("conv-1952", "turn-1952") not in m._PENDING_SETTLEMENTS
    assert m.turn_status("conv-1952", "turn-1952") == "completed"

