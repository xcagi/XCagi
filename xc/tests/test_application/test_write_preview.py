"""Employee file writes expose a diff and a reversible snapshot."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

from app.mod_sdk.employee_tools import write_preview as preview
from app.mod_sdk.employee_tools.employee_tool_ports import WorkspacePorts
from app.mod_sdk.employee_tools.workspace import patch_file, write_file


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("MODSTORE_RUNTIME_DIR", str(tmp_path / "runtime"))
    yield


def test_write_returns_diff_and_undo_restores_original(tmp_path):
    target = tmp_path / "notes.md"
    target.write_text("第一行\n旧内容\n", encoding="utf-8")
    ctx = {"workspace_root": str(tmp_path)}

    result = run(
        write_file(None, {"confirm": True, "path": "notes.md", "content": "第一行\n新内容\n"}, ctx)
    )
    assert result["ok"] is True
    assert result["snapshot_id"]
    assert any(line.startswith("-旧内容") for line in result["diff"])
    assert any(line.startswith("+新内容") for line in result["diff"])
    assert target.read_text(encoding="utf-8") == "第一行\n新内容\n"

    undo = run(
        write_file(
            None,
            {"confirm": True, "path": "notes.md", "undo_snapshot_id": result["snapshot_id"]},
            ctx,
        )
    )
    assert undo["ok"] is True
    assert target.read_text(encoding="utf-8") == "第一行\n旧内容\n"


def test_undo_removes_file_created_by_write(tmp_path):
    ctx = {"workspace_root": str(tmp_path)}
    created = run(write_file(None, {"confirm": True, "path": "new.txt", "content": "内容"}, ctx))
    assert (tmp_path / "new.txt").is_file()

    undo = run(
        write_file(
            None,
            {"confirm": True, "path": "new.txt", "undo_snapshot_id": created["snapshot_id"]},
            ctx,
        )
    )
    assert undo["ok"] is True
    assert not (tmp_path / "new.txt").exists()


def test_undo_refuses_when_file_changed_after_write(tmp_path):
    target = tmp_path / "notes.md"
    target.write_text("原始", encoding="utf-8")
    ctx = {"workspace_root": str(tmp_path)}
    result = run(write_file(None, {"confirm": True, "path": "notes.md", "content": "第一次"}, ctx))
    target.write_text("外部修改", encoding="utf-8")

    undo = run(
        write_file(
            None,
            {"confirm": True, "path": "notes.md", "undo_snapshot_id": result["snapshot_id"]},
            ctx,
        )
    )
    assert undo["ok"] is False
    assert "又被修改" in undo["error"]
    assert target.read_text(encoding="utf-8") == "外部修改"


def test_diff_is_truncated_for_large_changes(tmp_path):
    before = "\n".join(f"line-{i}" for i in range(400))
    after = "\n".join(f"changed-{i}" for i in range(400))
    diff, truncated = preview.build_unified_diff("big.txt", before, after, max_lines=20)
    assert truncated is True
    assert len(diff) == 20


@pytest.mark.parametrize("scope", ["path", "workspace_root", "user_id", "tenant_id", "mod_id"])
def test_snapshot_cannot_restore_another_target_or_identity(tmp_path, scope):
    ctx = {
        "workspace_root": str(tmp_path),
        "user_id": "alice",
        "tenant_id": "acme",
        "mod_id": "writer",
    }
    (tmp_path / "secret.txt").write_text("private before", encoding="utf-8")
    written = run(
        write_file(None, {"confirm": True, "path": "secret.txt", "content": "same after"}, ctx)
    )
    other_ctx, path = dict(ctx), "secret.txt"
    if scope == "path":
        path = "other.txt"
        (tmp_path / path).write_text("same after", encoding="utf-8")
    elif scope == "workspace_root":
        other_root = tmp_path / "other-workspace"
        other_root.mkdir()
        (other_root / path).write_text("same after", encoding="utf-8")
        other_ctx[scope] = str(other_root)
    else:
        other_ctx[scope] = "different"
    restored = run(
        write_file(
            None,
            {"confirm": True, "path": path, "undo_snapshot_id": written["snapshot_id"]},
            other_ctx,
        )
    )
    assert restored["ok"] is False
    assert (Path(other_ctx["workspace_root"]) / path).read_text() == "same after"


def test_snapshot_ids_cannot_escape_the_snapshot_directory(tmp_path):
    outside = tmp_path / "outside"
    outside.with_suffix(".json").write_text('{"existed": true}', encoding="utf-8")
    assert preview.read_snapshot(str(outside), target=tmp_path / "target", context={}) is None
    assert preview.read_snapshot("../outside", target=tmp_path / "target", context={}) is None


def test_undo_preserves_original_bytes_and_rejects_corrupted_backup(tmp_path):
    target = tmp_path / "legacy.txt"
    original = b"windows\r\nbytes\xff\r\n"
    target.write_bytes(original)
    ctx = {"workspace_root": str(tmp_path)}
    written = run(
        write_file(None, {"confirm": True, "path": target.name, "content": "new\r\n"}, ctx)
    )
    undo_params = {"confirm": True, "path": target.name, "undo_snapshot_id": written["snapshot_id"]}
    backup = preview.snapshot_root(target, ctx) / f"{written['snapshot_id']}.bak"
    backup.write_bytes(b"corrupted")
    assert run(write_file(None, undo_params, ctx))["ok"] is False
    assert target.read_bytes() == b"new\r\n"
    backup.write_bytes(original)
    assert run(write_file(None, undo_params, ctx))["ok"] is True
    assert target.read_bytes() == original


@pytest.mark.parametrize("delete", [False, True])
def test_real_git_patch_is_snapshotted_before_write_and_can_be_undone(tmp_path, delete):
    target = tmp_path / "notes.txt"
    target.write_bytes(b"old\n")
    ctx = {"workspace_root": str(tmp_path)}

    async def git_run(args, *, cwd, timeout):
        if "--check" not in args:
            snapshots = list(preview.snapshot_root(target, ctx).glob("*.bak"))
            assert len(snapshots) == 1
            assert snapshots[0].read_bytes() == b"old\n"
        result = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout)
        return {"ok": result.returncode == 0, "stdout": result.stdout, "stderr": result.stderr}

    patch = (
        "--- a/notes.txt\n+++ /dev/null\n@@ -1 +0,0 @@\n-old\n"
        if delete
        else "--- a/notes.txt\n+++ b/notes.txt\n@@ -1 +1 @@\n-old\n+new\n"
    )
    ports = WorkspacePorts(root=tmp_path, run=git_run)
    written = run(patch_file(ports, {"confirm": True, "path": target.name, "patch": patch}, ctx))
    assert written["ok"] is True
    assert target.exists() is not delete
    restored = run(
        patch_file(
            ports,
            {"confirm": True, "path": target.name, "undo_snapshot_id": written["snapshot_id"]},
            ctx,
        )
    )
    assert restored["ok"] is True
    assert target.read_bytes() == b"old\n"


def test_host_budget_blocks_write_and_retains_undo_after_reopen(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta

    target = tmp_path / "notes.txt"
    target.write_bytes(b"original")
    ctx = {"workspace_root": str(tmp_path), "user_id": "one", "tenant_id": "t", "mod_id": "mod"}
    root = preview.snapshot_root(target, ctx)
    limits = {root.name: {"max_count": 1, "max_age_seconds": 10, "max_bytes": 2000}}
    monkeypatch.setenv("XCAGI_WRITE_SNAPSHOT_LIMITS", json.dumps(limits))
    params = {"confirm": True, "path": target.name, "content": "next"}
    first = run(write_file(None, params, ctx))
    assert first["ok"] and first["snapshot_status"] == "retained"
    meta = root / (first["snapshot_id"] + ".json")
    data = json.loads(meta.read_bytes())
    data["created_at"] = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    meta.write_text(json.dumps(data), encoding="utf-8")
    foreign = root / "customer-note.txt"
    foreign.write_text("leave intact")
    status = preview.read_snapshot(first["snapshot_id"], target=target, context=ctx)
    assert status["snapshot_status"] == "retained" and status["retention_window_elapsed"]
    expected = sum(p.stat().st_size for p in root.glob(first["snapshot_id"] + ".*"))
    fake = {"XCAGI_WRITE_SNAPSHOT_LIMITS": "{}", "max_count": 999, "delete_expired": True}
    blocked = run(write_file(None, {**params, "content": "lost", **fake}, {**ctx, **fake}))
    assert not blocked["ok"] and blocked["snapshot_status"] == "blocked"
    assert (
        blocked["snapshot_count"],
        blocked["snapshot_bytes"],
        blocked["past_retention_window"],
    ) == (1, expected, 1)
    assert target.read_bytes() == b"next" and foreign.read_text() == "leave intact"
    undo = run(write_file(None, {**params, "undo_snapshot_id": first["snapshot_id"]}, ctx))
    assert undo["ok"] and target.read_bytes() == b"original"
    assert len(list(root.glob("*.bak"))) == 1
    assert run(write_file(None, params, {**ctx, "tenant_id": "other"}))["ok"]


@pytest.mark.parametrize("damage", ["pending", "orphan", "invalid", "bytes", "busy"])
def test_budget_is_fail_closed_for_held_or_unverifiable_snapshots(tmp_path, monkeypatch, damage):
    target = tmp_path / "file.txt"
    target.write_bytes(b"original")
    ctx = {"workspace_root": str(tmp_path), "user_id": "owner"}
    root = preview.snapshot_root(target, ctx)
    monkeypatch.setenv("XCAGI_WRITE_SNAPSHOT_LIMITS", json.dumps({root.name: {"max_count": 1}}))
    params = {"confirm": True, "path": target.name, "content": "changed"}
    if damage == "pending":
        preview.save_snapshot(
            target.name, b"original", None, target=target, context=ctx, pending=True
        )
    if damage in {"orphan", "invalid"}:
        root.mkdir(parents=True)
        (root / ("0" * 32 + ".bak")).write_bytes(b"preserved")
        if damage == "invalid":
            (root / ("0" * 32 + ".json")).write_text("{}")
    if damage == "bytes":
        monkeypatch.setenv("XCAGI_WRITE_SNAPSHOT_LIMITS", json.dumps({root.name: {"max_bytes": 1}}))
    if damage == "busy":
        with preview.snapshot_write_lock(target, ctx):
            result = run(write_file(None, params, ctx))
    else:
        result = run(write_file(None, params, ctx))
    assert result["snapshot_status"] == "blocked" and target.read_bytes() == b"original"
    if damage == "pending":
        assert result["pending_count"] == 1 and len(list(root.glob("*.bak"))) == 1
    if damage in {"orphan", "invalid"}:
        assert result["snapshot_reason"] == "unverifiable_snapshot_scope"
        assert (root / ("0" * 32 + ".bak")).read_bytes() == b"preserved"


def test_prepared_real_patch_blocks_a_concurrent_undo(tmp_path, monkeypatch):
    target = tmp_path / "doc.txt"
    target.write_bytes(b"old\n")
    ctx = {"workspace_root": str(tmp_path)}
    root = preview.snapshot_root(target, ctx)
    monkeypatch.setenv("XCAGI_WRITE_SNAPSHOT_LIMITS", json.dumps({root.name: {"max_count": 3}}))
    prior = run(write_file(None, {"confirm": True, "path": target.name, "content": "old\n"}, ctx))

    async def git_run(args, *, cwd, timeout):
        if "--check" not in args:
            attempt = await write_file(
                None,
                {"confirm": True, "path": target.name, "undo_snapshot_id": prior["snapshot_id"]},
                ctx,
            )
            assert not attempt["ok"] and attempt["snapshot_reason"] == "snapshot_busy"
        result = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout)
        return {"ok": result.returncode == 0, "stdout": result.stdout, "stderr": result.stderr}

    result = run(
        patch_file(
            WorkspacePorts(root=tmp_path, run=git_run),
            {
                "confirm": True,
                "path": target.name,
                "patch": "--- a/doc.txt\n+++ b/doc.txt\n@@ -1 +1 @@\n-old\n+new\n",
            },
            ctx,
        )
    )
    assert result["ok"] and target.read_bytes() == b"new\n"
    assert result["prior_snapshot_usage"]["snapshot_count"] == 1


@pytest.mark.skipif(os.name != "posix", reason="requires POSIX file modes")
@pytest.mark.parametrize("mixed", [False, True])
def test_explicit_git_mode_patch_is_rejected_before_snapshot(tmp_path, mixed):
    target = tmp_path / "notes.txt"
    target.write_bytes(b"old\n")
    target.chmod(0o644)
    ctx = {"workspace_root": str(tmp_path)}
    patch = "diff --git a/notes.txt b/notes.txt\nold mode 100644\nnew mode 100755\n"
    if mixed:
        patch += "--- a/notes.txt\n+++ b/notes.txt\n@@ -1 +1 @@\n-old\n+new\n"
    checked = subprocess.run(
        ["git", "apply", "--check"], input=patch, cwd=tmp_path, capture_output=True, text=True
    )
    assert checked.returncode == 0, checked.stderr

    async def forbidden_run(*args, **kwargs):
        raise AssertionError("unsupported patch must not invoke Git")

    result = run(
        patch_file(
            WorkspacePorts(root=tmp_path, run=forbidden_run),
            {"confirm": True, "path": target.name, "patch": patch},
            ctx,
        )
    )
    assert not result["ok"]
    assert target.read_bytes() == b"old\n"
    assert stat.S_IMODE(target.stat().st_mode) == 0o644
    assert not preview.snapshot_root(target, ctx).exists()


@pytest.mark.skipif(os.name != "posix", reason="requires POSIX file modes")
@pytest.mark.parametrize("delete", [False, True])
def test_git_patch_undo_restores_original_permissions(tmp_path, delete):
    target = tmp_path / "notes.txt"
    target.write_bytes(b"old\n")
    target.chmod(0o640)
    ctx = {"workspace_root": str(tmp_path)}

    async def git_run(args, *, cwd, timeout):
        result = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout)
        return {"ok": result.returncode == 0, "stdout": result.stdout, "stderr": result.stderr}

    patch = (
        "--- a/notes.txt\n+++ /dev/null\n@@ -1 +0,0 @@\n-old\n"
        if delete
        else "--- a/notes.txt\n+++ b/notes.txt\n@@ -1 +1 @@\n-old\n+new\n"
    )
    written = run(
        patch_file(
            WorkspacePorts(root=tmp_path, run=git_run),
            {"confirm": True, "path": target.name, "patch": patch},
            ctx,
        )
    )
    assert written["ok"]
    snapshot_id = written["snapshot_id"]
    meta = preview.read_snapshot(snapshot_id, target=target, context=ctx)
    assert meta["before_mode"] == 0o640
    assert meta["after_mode"] == (None if delete else stat.S_IMODE(target.stat().st_mode))
    undo = {"confirm": True, "path": target.name, "undo_snapshot_id": snapshot_id}
    if not delete:
        observed = meta["after_mode"]
        external = 0o600 if observed != 0o600 else 0o640
        target.chmod(external)
        assert not run(write_file(None, undo, ctx))["ok"]
        assert target.read_bytes() == b"new\n"
        assert stat.S_IMODE(target.stat().st_mode) == external
        target.chmod(observed)
    restored = run(write_file(None, undo, ctx))
    assert restored["ok"] and restored["permission_status"] == "verified"
    assert target.read_bytes() == b"old\n"
    assert stat.S_IMODE(target.stat().st_mode) == 0o640


@pytest.mark.skipif(os.name != "posix", reason="requires POSIX file modes")
@pytest.mark.parametrize("legacy", [False, True])
def test_write_undo_rejects_changed_mode_or_reports_legacy_unknown(tmp_path, legacy):
    target = tmp_path / "notes.txt"
    target.write_bytes(b"old\n")
    target.chmod(0o640)
    ctx = {"workspace_root": str(tmp_path)}
    written = run(
        write_file(None, {"confirm": True, "path": target.name, "content": "new\n"}, ctx)
    )
    assert written["ok"]
    snapshot_id = written["snapshot_id"]
    if legacy:
        path = preview.snapshot_root(target, ctx) / (snapshot_id + ".json")
        meta = json.loads(path.read_bytes())
        del meta["before_mode"]
        del meta["after_mode"]
        path.write_text(json.dumps(meta), encoding="utf-8")
    target.chmod(0o600)
    restored = run(
        write_file(None, {"confirm": True, "path": target.name, "undo_snapshot_id": snapshot_id}, ctx)
    )
    assert restored["ok"] is legacy
    if legacy:
        assert restored["permission_status"] == "unknown"
        assert "无法核验" in restored["summary"]
    assert target.read_bytes() == (b"old\n" if legacy else b"new\n")
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


@pytest.mark.skipif(os.name != "posix", reason="requires POSIX file modes")
def test_legacy_deleted_snapshot_cannot_guess_original_mode(tmp_path):
    target = tmp_path / "notes.txt"
    target.write_bytes(b"old\n")
    target.chmod(0o600)
    ctx = {"workspace_root": str(tmp_path)}
    meta = preview.save_snapshot(target.name, b"old\n", None, target=target, context=ctx)
    target.unlink()
    path = preview.snapshot_root(target, ctx) / (meta["snapshot_id"] + ".json")
    old = json.loads(path.read_bytes())
    del old["before_mode"]
    del old["after_mode"]
    path.write_text(json.dumps(old), encoding="utf-8")
    restored = preview.restore_snapshot(meta["snapshot_id"], target, context=ctx)
    assert not restored["ok"] and not target.exists()


@pytest.mark.skipif(os.name != "posix", reason="requires POSIX file modes")
def test_snapshot_rejects_invalid_permission_evidence(tmp_path):
    target = tmp_path / "notes.txt"
    target.write_bytes(b"old\n")
    target.chmod(0o640)
    ctx = {"workspace_root": str(tmp_path)}
    written = run(
        write_file(None, {"confirm": True, "path": target.name, "content": "new\n"}, ctx)
    )
    assert written["ok"]
    snapshot_id = written["snapshot_id"]
    path = preview.snapshot_root(target, ctx) / (snapshot_id + ".json")
    meta = json.loads(path.read_bytes())
    meta["before_mode"] = 0o4755
    path.write_text(json.dumps(meta), encoding="utf-8")
    assert not preview.restore_snapshot(snapshot_id, target, context=ctx)["ok"]
    assert target.read_bytes() == b"new\n"
    assert stat.S_IMODE(target.stat().st_mode) == 0o640
