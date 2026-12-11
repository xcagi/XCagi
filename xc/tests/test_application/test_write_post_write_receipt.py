"""Ordinary file writes must retain reconciliation evidence after publication."""
from __future__ import annotations

import asyncio
import json

import pytest

from app.mod_sdk.employee_tools import workspace, write_preview
from app.mod_sdk.employee_tools.employee_tool_ports import WorkspacePorts


@pytest.mark.parametrize(
    "fault,skip_snapshot",
    [
        ("snapshot", False),
        ("snapshot", True),
        ("identity", False),
        ("identity", True),
        ("none", False),
        ("none", True),
        ("publication", False),
        ("prewrite", False),
    ],
)
def test_write_post_write_receipt(tmp_path, monkeypatch, fault, skip_snapshot):
    monkeypatch.setenv("MODSTORE_RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.delenv("XCAGI_WRITE_SNAPSHOT_LIMITS", raising=False)
    target = tmp_path / "note.txt"
    target.write_bytes(b"old")
    ctx = {"workspace_root": str(tmp_path)}
    if skip_snapshot:
        monkeypatch.setattr(write_preview, "_MAX_SNAPSHOT_BYTES", 1)

    if fault in {"snapshot", "identity", "publication"}:
        def fail_snapshot(*args, **kwargs):
            assert target.read_bytes() == b"new"
            if fault == "publication":
                raise write_preview.SnapshotPublicationUnknown(kwargs["prepared"]["snapshot_id"])
            if fault == "identity":
                raise write_preview.SnapshotTargetBlocked("snapshot_target_changed")
            raise OSError("injected snapshot evidence failure")

        monkeypatch.setattr(workspace, "snapshot_payload", fail_snapshot)
    if fault == "prewrite":
        def reject_write(*args, **kwargs):
            raise write_preview.SnapshotTargetBlocked("snapshot_target_changed")

        monkeypatch.setattr(workspace, "write_snapshot_bytes", reject_write)

    async def unexpected_run(*args, **kwargs):
        pytest.fail("ordinary file write must not invoke a subprocess")

    receipt = asyncio.run(
        workspace.write_file(
            WorkspacePorts(root=tmp_path, run=unexpected_run),
            {"confirm": True, "path": target.name, "content": "new"},
            ctx,
        )
    )
    if fault == "prewrite":
        assert not receipt["ok"] and not receipt.get("outcome_unknown")
        assert target.read_bytes() == b"old"
        return

    assert target.read_bytes() == b"new"
    if fault == "none":
        assert receipt["ok"]
        if skip_snapshot:
            assert receipt["snapshot_skipped"] == "文件过大"
        else:
            assert receipt["snapshot_status"] == "retained"
        return

    assert not receipt["ok"] and receipt["outcome_unknown"] is True
    assert receipt["retryable"] is False and receipt["reconciliation_required"] is True
    assert receipt["execution"] == {"outcome": "unknown", "committed": None}
    assert receipt["snapshot_reason"] == (
        "snapshot_publication_failed" if fault == "publication" else "write_post_write_io_failed"
    )
    if skip_snapshot:
        assert "snapshot_id" not in receipt and receipt["snapshot_skipped"] == "文件过大"
    else:
        root = write_preview.snapshot_root(target, ctx)
        sid = receipt["snapshot_id"]
        assert (root / f"{sid}.bak").read_bytes() == b"old"
        assert json.loads((root / f"{sid}.json").read_text(encoding="utf-8"))["pending"] is True
