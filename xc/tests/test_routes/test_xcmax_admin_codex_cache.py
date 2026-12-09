"""Content-verified Codex archive aggregation regressions."""

from __future__ import annotations

import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest

from app.application.admin_control.protocols import ErrorPolicy
from app.fastapi_routes.admin_control import usage_sources
from app.utils.operational_errors import RECOVERABLE_ERRORS


def _source():
    source = usage_sources.UsageSources(
        errors=ErrorPolicy(lambda: RECOVERABLE_ERRORS, logging.getLogger(__name__)),
        to_int=lambda value: source._to_int(value),
        to_float=lambda value: source._to_float(value),
    )
    return source


def _event(n, model="m"):
    return "\n".join(
        (
            json.dumps({"type": "session_meta", "payload": {"model": model}}),
            json.dumps(
                {
                    "type": "event_msg",
                    "payload": {
                        "type": "token_count",
                        "info": {
                            "total_token_usage": {
                                "input_tokens": n,
                                "cached_input_tokens": 1,
                                "output_tokens": 2,
                                "reasoning_output_tokens": 1,
                                "total_tokens": n + 2,
                            }
                        },
                    },
                }
            ),
            "",
        )
    )


@pytest.fixture
def archive(tmp_path, monkeypatch):
    monkeypatch.setattr(os.path, "expanduser", lambda _: str(tmp_path))
    return tmp_path


def test_unchanged_content_and_same_size_rewrite(archive):
    p = archive / "a.jsonl"
    p.write_text(_event(8), encoding="utf-8")
    source = _source()
    first = source._collect_codex_usage()
    assert first["total_tokens"] == 10
    with patch("json.loads", wraps=json.loads) as loads:
        assert source._collect_codex_usage() == first
        assert loads.call_count == 0
        st = p.stat()
        p.write_text(_event(9), encoding="utf-8")
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
        assert source._collect_codex_usage()["total_tokens"] == 11
        assert loads.call_count == 2


def test_duplicate_add_delete_and_append(archive):
    p = archive / "a.jsonl"
    p.write_text(_event(8), encoding="utf-8")
    source = _source()
    source._collect_codex_usage()
    q = archive / "b.jsonl"
    q.write_text(_event(8), encoding="utf-8")
    result = source._collect_codex_usage()
    assert (result["total_tokens"], result["sessions_with_tokens"]) == (20, 2)
    q.unlink()
    assert source._collect_codex_usage()["total_tokens"] == 10
    with p.open("a", encoding="utf-8") as handle:
        handle.write(_event(9, "other"))
    result = source._collect_codex_usage()
    assert (result["total_tokens"], result["sessions_with_tokens"]) == (21, 1)
    assert list(result["by_model"]) == ["other", "m"]


def test_permission_rechecked_even_after_cache_hit(archive):
    p = archive / "a.jsonl"
    p.write_text(_event(8), encoding="utf-8")
    source = _source()
    source._collect_codex_usage()
    real_open = open

    def deny(path, *args, **kwargs):
        if str(path) == str(p):
            raise PermissionError("denied")
        return real_open(path, *args, **kwargs)

    with patch("builtins.open", side_effect=deny):
        assert source._collect_codex_usage()["total_tokens"] == 0
    assert source._collect_codex_usage()["total_tokens"] == 10


def test_malformed_json_and_unexpected_shape_preserve_policy(archive):
    p = archive / "a.jsonl"
    p.write_text(_event(8) + "not json\n", encoding="utf-8")
    source = _source()
    assert source._collect_codex_usage()["total_tokens"] == 10
    p.write_text(_event(8) + "null\n", encoding="utf-8")
    with pytest.raises(AttributeError):
        source._collect_codex_usage()


def test_recoverable_partial_result_is_not_cached(archive):
    p = archive / "a.jsonl"
    p.write_text(_event(8) + _event(9), encoding="utf-8")
    source = _source()

    def fail_on_nine(value):
        if value == 9:
            raise ValueError("injected conversion failure")
        return source._to_int(value)

    source._call_to_int = fail_on_nine
    result = source._collect_codex_usage()
    assert (result["total_tokens"], result["sessions_with_tokens"]) == (10, 0)
    with patch("json.loads", wraps=json.loads) as loads:
        assert source._collect_codex_usage() == result
        assert loads.call_count == 4


def test_limits_and_eviction_fall_back_to_reader(archive, monkeypatch):
    monkeypatch.setattr(usage_sources, "_CODEX_CACHE_MAX_ENTRIES", 1)
    (archive / "a.jsonl").write_text(_event(8), encoding="utf-8")
    (archive / "b.jsonl").write_text(_event(9), encoding="utf-8")
    source = _source()
    source._collect_codex_usage()
    assert len(source._codex_cache) == 1
    with patch("json.loads", wraps=json.loads) as loads:
        assert source._collect_codex_usage()["total_tokens"] == 21
        assert loads.call_count == 2
    monkeypatch.setattr(usage_sources, "_CODEX_CACHE_READ_LIMIT", 1)
    with patch("json.loads", wraps=json.loads) as loads:
        assert source._collect_codex_usage()["total_tokens"] == 21
        assert loads.call_count == 4


def test_concurrent_read_and_no_output_alias(archive):
    (archive / "a.jsonl").write_text(_event(8), encoding="utf-8")
    source = _source()
    first = source._collect_codex_usage()
    first["by_model"]["m"]["total"] = 999
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda _: source._collect_codex_usage(), range(32)))
    assert all(
        result["by_model"]["m"]["total"] == 10 and result["total_tokens"] == 10
        for result in results
    )

@pytest.mark.parametrize("files", [3, 4, 6])
def test_oversized_scan_keeps_its_cached_window_and_reads_changed_archives(archive, monkeypatch, files):
    monkeypatch.setattr(usage_sources, "_CODEX_CACHE_MAX_ENTRIES", 3)
    paths = [archive / f"{i}.jsonl" for i in range(files)]
    for i, path in enumerate(paths):
        path.write_text(_event(i), encoding="utf-8")
    source = _source()
    expected = source._collect_codex_usage()
    with patch("json.loads", wraps=json.loads) as loads:
        assert source._collect_codex_usage() == expected
        assert loads.call_count == 2 * (files - 3)
    paths[-1].write_text(_event(9), encoding="utf-8")
    paths[0].unlink()
    assert source._collect_codex_usage() == _source()._collect_codex_usage()
    assert len(source._codex_cache) <= 3
