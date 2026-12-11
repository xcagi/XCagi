"""Post-publication patch readback errors must preserve reconciliation evidence."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import tempfile
from pathlib import Path

import pytest

from app.mod_sdk.employee_tools import workspace, write_preview
from app.mod_sdk.employee_tools.employee_tool_ports import WorkspacePorts


@pytest.mark.parametrize(
    "fault,skip_snapshot",
    [
        ("readback", False),
        ("snapshot", False),
        ("readback", True),
        ("snapshot", True),
        ("none", False),
        ("preapply", False),
        ("publication", False),
        ("cleanup", False),
        ("cleanup", True),
        ("snapshot_cleanup", False),
        ("snapshot_cleanup", True),
        ("publication_cleanup", False),
        ("preapply_cleanup", False),
    ],
)
def test_patch_post_write_receipt(tmp_path, monkeypatch, fault, skip_snapshot):
    monkeypatch.setenv("MODSTORE_RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.delenv("XCAGI_WRITE_SNAPSHOT_LIMITS", raising=False)
    target = tmp_path / "note.txt"
    target.write_bytes(b"old\n")
    ctx = {"workspace_root": str(tmp_path)}
    if skip_snapshot:
        monkeypatch.setattr(write_preview, "_MAX_SNAPSHOT_BYTES", 1)
    read = Path.read_bytes
    if fault == "readback":
        def fail_after_write(self):
            data = read(self)
            if self == target and data == b"new\n":
                raise OSError("injected readback failure")
            return data

        monkeypatch.setattr(Path, "read_bytes", fail_after_write)
    if fault in {"snapshot", "publication", "snapshot_cleanup", "publication_cleanup"}:
        def fail_snapshot(*args, **kwargs):
            if fault in {"publication", "publication_cleanup"}:
                raise write_preview.SnapshotPublicationUnknown(kwargs["prepared"]["snapshot_id"])
            raise OSError("injected snapshot evidence failure")

        monkeypatch.setattr(workspace, "snapshot_payload", fail_snapshot)

    if fault.endswith("cleanup"):
        cleanup = tempfile.TemporaryDirectory.cleanup

        def fail_cleanup(self):
            cleanup(self)
            if Path(self.name).name.startswith(".xc-patch-") and (
                fault == "preapply_cleanup" or read(target) == b"new\n"
            ):
                raise OSError("injected private directory cleanup failure")

        monkeypatch.setattr(tempfile.TemporaryDirectory, "cleanup", fail_cleanup)

    async def git_run(args, *, cwd, timeout, env=None):
        if fault in {"preapply", "preapply_cleanup"} and "--check" not in args:
            return {"ok": False, "stderr": "injected apply failure"}
        result = subprocess.run(
            args, cwd=cwd, timeout=timeout, env={**os.environ, **(env or {})},
            capture_output=True, text=True,
        )
        return {"ok": result.returncode == 0, "stdout": result.stdout, "stderr": result.stderr}

    receipt = asyncio.run(
        workspace.patch_file(
            WorkspacePorts(root=tmp_path, run=git_run),
            {
                "confirm": True,
                "path": target.name,
                "patch": "--- a/note.txt\n+++ b/note.txt\n@@ -1 +1 @@\n-old\n+new\n",
            },
            ctx,
        )
    )
    if fault in {"preapply", "preapply_cleanup"}:
        assert not receipt["ok"] and not receipt.get("outcome_unknown")
        assert read(target) == b"old\n"
        return
    assert read(target) == b"new\n"
    if fault == "none":
        assert receipt["ok"] and receipt["snapshot_status"] == "retained"
        return
    assert not receipt["ok"] and receipt["outcome_unknown"] is True
    assert receipt["retryable"] is False and receipt["reconciliation_required"] is True
    assert receipt["execution"] == {"outcome": "unknown", "committed": None}
    assert receipt["snapshot_reason"] == (
        "snapshot_publication_failed"
        if fault in {"publication", "publication_cleanup"}
        else "patch_post_write_io_failed"
    )
    if skip_snapshot:
        assert "snapshot_id" not in receipt and receipt["snapshot_skipped"] == "文件过大"
    else:
        root = write_preview.snapshot_root(target, ctx)
        sid = receipt["snapshot_id"]
        assert read(root / f"{sid}.bak") == b"old\n"
        metadata = json.loads((root / f"{sid}.json").read_text(encoding="utf-8"))
        # A cleanup failure after successful snapshot finalization retains finalized evidence.
        assert metadata["pending"] is (fault != "cleanup")
