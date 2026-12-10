"""Regression tests for MemoryV2 snapshot verification size bounds (#2116)."""

from __future__ import annotations

import json

import pytest

from app.application import memory_v2_facade as facade


class _DummyBackend:
    @staticmethod
    def decode_snapshot(payload):
        return payload


def test_memory_snapshot_exceeding_limit_raises_runtime_error_not_value_error(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(facade, "_MAX_MEMORY_SNAPSHOT_BYTES", 64)
    path = tmp_path / "memory.json"
    path.write_text(json.dumps({"owner": "x" * 128}), encoding="utf-8")

    with pytest.raises(RuntimeError, match="exceeds bounded verification limit"):
        facade._memory_snapshot(_DummyBackend, path)


def test_memory_snapshot_within_limit_decodes_normally(tmp_path, monkeypatch):
    monkeypatch.setattr(facade, "_MAX_MEMORY_SNAPSHOT_BYTES", 1024)
    path = tmp_path / "memory.json"
    path.write_text(json.dumps({"owner-a": {"records": [1]}}), encoding="utf-8")

    result = facade._memory_snapshot(_DummyBackend, path)
    assert result == {"owner-a": {"records": [1]}}


def test_memory_snapshot_empty_file_raises_value_error(tmp_path):
    path = tmp_path / "empty.json"
    path.write_bytes(b"")

    with pytest.raises(ValueError, match="not a bounded regular file"):
        facade._memory_snapshot(_DummyBackend, path)
