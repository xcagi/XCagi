"""Unknown I/O outcomes retain the original bounded pending snapshots."""

import pytest

from app.mod_sdk.employee_tools import write_preview as preview
from app.mod_sdk.employee_tools.workspace import write_file
from tests.test_application.test_write_preview import _runtime as _runtime
from tests.test_application.test_write_preview import run


@pytest.mark.parametrize("phase", ["before", "truncate", "partial", "flush"])
@pytest.mark.parametrize("has_snapshot", [True, False])
def test_write_io_failure_keeps_unknown_receipt(tmp_path, monkeypatch, phase, has_snapshot):
    from app.mod_sdk.employee_tools import workspace

    monkeypatch.delenv("XCAGI_WRITE_SNAPSHOT_LIMITS", raising=False)
    target = tmp_path / "notes.txt"
    original = b"original" if has_snapshot else b"x" * (2 * 1024 * 1024 + 1)
    target.write_bytes(original)
    ctx = {"workspace_root": str(tmp_path), "tenant_id": "a"}

    def fail_write(target, content, **kwargs):
        if phase == "before":
            raise OSError("injected before write")
        with target.open("r+b") as stream:
            stream.truncate(0)
            if phase == "truncate":
                raise OSError("injected after truncate")
            stream.write(content[:2] if phase == "partial" else content)
            stream.flush()
            raise OSError("injected write or flush failure")

    monkeypatch.setattr(workspace, "write_snapshot_bytes", fail_write)
    result = run(
        write_file(None, {"confirm": True, "path": target.name, "content": "changed"}, ctx)
    )
    assert not result["ok"]
    assert result["retryable"] is False
    assert result["outcome_unknown"] is True
    assert result["reconciliation_required"] is True
    assert result["execution"] == {"outcome": "unknown", "committed": None}
    assert result["snapshot_status"] == "blocked"
    assert result["snapshot_reason"] == "target_write_io_failed"
    expected = {"before": original, "truncate": b"", "partial": b"ch", "flush": b"changed"}
    assert target.read_bytes() == expected[phase]
    if has_snapshot:
        snapshot_id = result["snapshot_id"]
        root = preview.snapshot_root(target, ctx)
        assert (root / f"{snapshot_id}.bak").read_bytes() == original
        assert preview.read_snapshot(snapshot_id, target=target, context=ctx)["pending"]
        other = {**ctx, "tenant_id": "b"}
        assert preview.read_snapshot(snapshot_id, target=target, context=other) is None
        undo = run(
            write_file(
                None, {"confirm": True, "path": target.name, "undo_snapshot_id": snapshot_id}, ctx
            )
        )
        assert not undo["ok"]
        assert target.read_bytes() == expected[phase]
    else:
        assert "snapshot_id" not in result
        assert result["snapshot_skipped"] == "文件过大"
