"""Unit tests for admin autonomy overview helpers."""

from __future__ import annotations

import asyncio
import json
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

from app.application.autonomy.admin_overview import (
    closure_gap_count,
    evaluate_cross_tier_gate_snapshot,
    extract_loop_run_summary,
    list_deploy_events,
    operating_metrics_windows,
    read_cross_tier_audit,
)


def test_list_deploy_events_reads_jsonl(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "deploy_events.jsonl"
    path.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "deploy_id": "d1",
                        "deployed_at": "2026-07-01T00:00:00Z",
                        "status": "success",
                        "head_branch": "main",
                        "source_workflow": "Deploy",
                        "commit_at": "2026-07-01T00:00:00Z",
                        "restored_at": None,
                    }
                ),
                json.dumps(
                    {
                        "deploy_id": "d2",
                        "deployed_at": "2026-07-02T00:00:00Z",
                        "status": "failed",
                        "head_branch": "main",
                        "source_workflow": "CI",
                        "commit_at": "2026-07-02T00:00:00Z",
                        "restored_at": None,
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("XCAGI_DEPLOY_EVENTS_PATH", str(path))
    data = list_deploy_events(limit=10)
    assert data["count"] == 2
    assert data["items"][0]["deploy_id"] == "d2"


def test_extract_loop_and_gap_helpers() -> None:
    summary = extract_loop_run_summary(
        {
            "memory": {
                "last_run": {
                    "run_id": "r1",
                    "status": "completed_held_for_remediation",
                    "branch": "devfleet/x",
                }
            }
        }
    )
    assert summary["run_id"] == "r1"
    assert summary["status"] == "completed_held_for_remediation"
    assert closure_gap_count({"data": {"gaps": [1, 2, 3]}}) == 3


def test_cross_tier_gate_snapshot_runs() -> None:
    snap = evaluate_cross_tier_gate_snapshot(
        {
            "server_manifest_frozen": False,
            "desktop_pending_rollback_marker": False,
        }
    )
    assert snap["ok"] is True
    assert len(snap["rules"]) == 3


def test_operating_metrics_windows_shape() -> None:
    data = operating_metrics_windows()
    assert "30" in data["windows"]
    assert "90" in data["windows"]
    assert "veto_rate" in data["windows"]["30"]


def test_cross_audit_statuses(tmp_path, monkeypatch):
    path = tmp_path / "audit.jsonl"
    monkeypatch.setenv("XCAGI_AUTONOMY_AUDIT_LOG_PATH", str(path))
    monkeypatch.setenv("XCAGI_AUTONOMY_DATA_DIR", str(tmp_path / "unused"))
    for content, expected in (
        (None, "not_connected"),
        ("", "empty"),
        ("{", "error"),
        (b"\xff", "error"),
    ):
        if isinstance(content, bytes):
            path.write_bytes(content)
        elif content is not None:
            path.write_text(content)
        assert read_cross_tier_audit(tier="server")["status"] == expected
    for age, status in ((0, "ready"), (48, "stale"), (-48, "unknown_freshness")):
        stamp = (datetime.now(UTC) - timedelta(hours=age)).isoformat()
        path.write_text(json.dumps({"timestamp": stamp, "action": {"type": "clear_logs"}}))
        result = read_cross_tier_audit(tier="server")
        assert (result["status"], result["last_event_at"], result["count"]) == (status, stamp, 1)
    monkeypatch.setattr(Path, "open", Mock(side_effect=PermissionError))
    assert read_cross_tier_audit(tier="server")["status"] == "error"


def test_cross_audit_mixed_corruption_is_not_ready(tmp_path, monkeypatch):
    path = tmp_path / "audit.jsonl"
    monkeypatch.setenv("XCAGI_AUTONOMY_AUDIT_LOG_PATH", str(path))
    path.write_text("{broken}\n" + json.dumps({"timestamp": datetime.now(UTC).isoformat()}))
    result = read_cross_tier_audit(tier="server")
    assert result["status"] == "error"
    assert result["error_code"] == "invalid_format"


def test_cross_audit_directory_and_stat_denial_are_explicit(tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_AUTONOMY_AUDIT_LOG_PATH", str(tmp_path))
    result = read_cross_tier_audit(tier="server")
    assert (result["status"], result["error_code"]) == ("error", "invalid_path")
    monkeypatch.setattr(Path, "stat", Mock(side_effect=PermissionError("private details")))
    result = read_cross_tier_audit(tier="server")
    assert (result["status"], result["error_code"]) == ("error", "permission_denied")
    assert "private details" not in json.dumps(result)


def test_cross_audit_bounded_tail_preserves_legacy_format_semantics(tmp_path, monkeypatch):
    path = tmp_path / "audit.jsonl"
    monkeypatch.setenv("XCAGI_AUTONOMY_AUDIT_LOG_PATH", str(path))
    # Older malformed JSON outside the selected nonblank tail is not parsed.
    path.write_text('{broken}\r\n{"id": 1}\u2028{"id": 2}\n \n', encoding="utf-8")
    result = read_cross_tier_audit(tier="server", limit=2)
    assert [row["id"] for row in result["items"]] == [2, 1]
    assert read_cross_tier_audit(tier="server", limit=3)["error_code"] == "invalid_format"
    # Even discarded history must decode successfully.
    path.write_bytes(b'\xff\n{"id": 2}\n')
    assert read_cross_tier_audit(tier="server", limit=1)["error_code"] == "invalid_format"
    path.write_text('{"id": 1}\n[]\n', encoding="utf-8")
    assert read_cross_tier_audit(tier="server", limit=1)["error_code"] == "invalid_format"


def test_cross_audit_tail_streams_without_read_text(tmp_path, monkeypatch):
    path = tmp_path / "audit.jsonl"
    monkeypatch.setenv("XCAGI_AUTONOMY_AUDIT_LOG_PATH", str(path))
    with path.open("w", encoding="utf-8") as stream:
        for index in range(1000):
            stream.write(json.dumps({"id": index, "detail": "汉字"}) + "\n\n")
    monkeypatch.setattr(Path, "read_text", Mock(side_effect=AssertionError("whole-file read")))
    result = read_cross_tier_audit(tier="server", limit=50)
    assert result["error_code"] is None
    assert [row["id"] for row in result["items"]] == list(range(999, 949, -1))


def test_admin_audit_reads_off_the_request_thread_only_after_authorization(tmp_path, monkeypatch):
    from app.application.autonomy import admin_overview
    from app.fastapi_routes.admin_control.autonomy import AutonomyAdmin

    path = tmp_path / "audit.jsonl"
    path.write_text('{"id":"original"}\n', encoding="utf-8")
    monkeypatch.setenv("XCAGI_AUTONOMY_AUDIT_LOG_PATH", str(path))
    request_thread = threading.get_ident()
    read_threads = []
    original_read = admin_overview.read_cross_tier_audit

    def observed_read(**kwargs):
        read_threads.append(threading.get_ident())
        return original_read(**kwargs)

    monkeypatch.setattr(admin_overview, "read_cross_tier_audit", observed_read)
    denied = object()
    gate = Mock(side_effect=[denied, None])
    controller = AutonomyAdmin(errors=(), gate=gate, approver=Mock(), duty_health=Mock())

    async def exercise():
        assert await controller.admin_autonomy_audit_cross_tier(Mock(), "server", 1) is denied
        assert not read_threads
        result = await controller.admin_autonomy_audit_cross_tier(Mock(), "server", 1)
        assert result["ok"] and result["items"] == [{"id": "original"}]
        assert len(read_threads) == 1 and read_threads[0] != request_thread

    asyncio.run(exercise())



def test_tolerant_audit_tail_skips_bad_rows_across_blocks(tmp_path, monkeypatch):
    from app.application.autonomy.admin_overview import _read_jsonl

    path = tmp_path / "events.jsonl"
    path.write_text('{"id":"old"}\n' + ('invalid ' + 'x' * 1024 + '\n') * 300
                    + 'null\u2028\u00a0{"id":"new"}\u00a0\ninvalid', encoding="utf-8")
    monkeypatch.setattr(Path, "read_text", Mock(side_effect=AssertionError("whole-file read")))
    assert _read_jsonl(path, limit=2) == [{"id": "new"}, {"id": "old"}]
    path.write_bytes(b"\xff\n" + b'{"id":"new"}\n' * 30000)
    assert _read_jsonl(path, limit=1) == []
