"""Snapshot readback uses the writer's capacity and preserves invalid originals."""

from __future__ import annotations

import json

import pytest

from app.application.memory_v2_facade import _memory_snapshot
from app.infrastructure.user_memory.json_storage import (
    JsonMemoryStorage,
    MemorySnapshotCapacityError,
)


@pytest.mark.parametrize("capacity_delta", [-1, 0, 1])
def test_memory_snapshot_uses_shared_utf8_byte_capacity(tmp_path, monkeypatch, capacity_delta):
    payload = {"owner": {"user_id": "owner", "preferences": {"note": "中文边界"}}}
    original = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    path = tmp_path / "memory.json"
    path.write_bytes(original)
    monkeypatch.setattr(JsonMemoryStorage, "MAX_SNAPSHOT_BYTES", len(original) + capacity_delta)

    if capacity_delta < 0:
        with pytest.raises(MemorySnapshotCapacityError, match="memory_snapshot_capacity_exceeded"):
            _memory_snapshot(JsonMemoryStorage, path)
    else:
        result = _memory_snapshot(JsonMemoryStorage, path)
        assert result["owner"].user_id == "owner"
        assert result["owner"].preferences == payload["owner"]["preferences"]
    assert path.read_bytes() == original


def test_memory_snapshot_empty_file_remains_invalid(tmp_path):
    path = tmp_path / "empty.json"
    path.write_bytes(b"")
    with pytest.raises(ValueError, match="not a bounded regular file") as error:
        _memory_snapshot(JsonMemoryStorage, path)
    assert not isinstance(error.value, MemorySnapshotCapacityError)
    assert path.read_bytes() == b""
