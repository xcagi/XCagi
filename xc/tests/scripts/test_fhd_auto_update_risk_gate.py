from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

FHD_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = FHD_ROOT / "scripts" / "deploy" / "fhd-auto-update.sh"
AUTONOMY_BRIDGE = FHD_ROOT / "scripts" / "deploy" / "lib" / "autonomy_gate.sh"


def _runtime(tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
    deploy_root = tmp_path / "deploy"
    (deploy_root / ".venv" / "bin").mkdir(parents=True)
    (deploy_root / "scripts" / "deploy").mkdir(parents=True, exist_ok=True)
    (deploy_root / "scripts" / "deploy" / "lib").mkdir(exist_ok=True)
    (deploy_root / "app").symlink_to(FHD_ROOT / "app", target_is_directory=True)
    (deploy_root / "config").symlink_to(FHD_ROOT / "config", target_is_directory=True)
    (deploy_root / "resources").symlink_to(FHD_ROOT / "resources", target_is_directory=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    flock = bin_dir / "flock"
    flock.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    flock.chmod(0o755)
    manifest = tmp_path / "fhd-manifest.json"
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
        "FHD_DEPLOY_ROOT": str(deploy_root),
        "FHD_MANIFEST_PATH": str(manifest),
        "FHD_DEPLOY_LOG": str(tmp_path / "deploy.log"),
        "FHD_AUTO_UPDATE_LOCK": str(tmp_path / "update.lock"),
        "FHD_AUTONOMY_PYTHON": sys.executable,
        "XCAGI_AUTONOMY_DATA_DIR": str(tmp_path / "autonomy"),
        "XCAGI_AUTONOMY_AUDIT_LOG_PATH": str(tmp_path / "autonomy" / "autonomy-audit-log.jsonl"),
        # Preserve coverage for the ledger approval state machine. The explicit
        # automatic-release test removes this override.
        "XCAGI_AUTONOMY_HIGH_RISK_POLICY": "require_human",
    }
    return deploy_root, manifest, env


def test_deploy_bridge_hard_blocks_prohibited_migration(tmp_path: Path) -> None:
    deploy_root = tmp_path / "deploy"
    deploy_root.mkdir()
    (deploy_root / "app").symlink_to(FHD_ROOT / "app", target_is_directory=True)
    (deploy_root / "config").symlink_to(FHD_ROOT / "config", target_is_directory=True)
    data_dir = tmp_path / "autonomy"
    command = f". {AUTONOMY_BRIDGE!s}; autonomy_evaluate_action db_migration migration:test-bridge"
    result = subprocess.run(
        ["bash", "-c", command],
        env={
            **os.environ,
            "FHD_DEPLOY_ROOT": str(deploy_root),
            "FHD_AUTONOMY_PYTHON": sys.executable,
            "XCAGI_AUTONOMY_DATA_DIR": str(data_dir),
            "XCAGI_AUTONOMY_AUDIT_LOG_PATH": str(data_dir / "autonomy-audit-log.jsonl"),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    audit = (data_dir / "autonomy-audit-log.jsonl").read_text(encoding="utf-8")
    assert '"action": "db_migration"' in audit
    assert '"decision": "prohibited"' in audit


def _manifest(*, approved: bool) -> dict:
    doc = {
        "artifact": "missing.tar.gz",
        "channel": "stable",
        "deploy_mode": "tarball",
        "git_sha": "abc123",
        "sha256": "0" * 64,
        "admin_console_sha256": "1" * 64,
        "archive_verifier_sha256": hashlib.sha256(
            (FHD_ROOT / "scripts/deploy/lib/verify_release_archive.py").read_bytes()
        ).hexdigest(),
        "version": "test",
    }
    if approved:
        doc["autonomy_approval"] = {
            "approved_by": "reviewer",
            "approval_id": "run-1",
            "environment": "production",
            "source": "github_environment",
        }
    return doc


def test_stable_auto_update_requires_human_approval(tmp_path: Path) -> None:
    _, manifest, env = _runtime(tmp_path)
    manifest.write_text(json.dumps(_manifest(approved=False)), encoding="utf-8")
    result = subprocess.run(["bash", str(SCRIPT)], env=env, text=True, capture_output=True)
    assert result.returncode == 77
    log = (tmp_path / "deploy.log").read_text(encoding="utf-8")
    assert "autonomy_guard 拒绝稳定通道发布" in log
    assert "artifact 不存在" not in log


@pytest.mark.parametrize("changed_field", ["git_sha", "sha256"])
def test_queued_staging_apply_rejects_changed_candidate_before_mutation(
    tmp_path: Path, changed_field: str
) -> None:
    deploy_root, manifest, env = _runtime(tmp_path)
    original = {
        **_manifest(approved=False),
        "channel": "staging",
        "git_sha": "a" * 40,
        "sha256": "b" * 64,
    }
    manifest.write_text(json.dumps(original), encoding="utf-8")
    changed = {
        **original,
        changed_field: "c" * (40 if changed_field == "git_sha" else 64),
    }
    replacement = tmp_path / "queued-candidate.json"
    replacement.write_text(json.dumps(changed), encoding="utf-8")
    # Candidate publication advances while this updater waits for its deployment lock.
    (tmp_path / "bin" / "flock").write_text(
        f"#!/bin/sh\ncp {shlex.quote(str(replacement))} {shlex.quote(str(manifest))}\n",
        encoding="utf-8",
    )
    identity = deploy_root / ".deploy-git-sha"
    identity.write_text("previous-release", encoding="utf-8")
    env.update(
        FHD_EXPECTED_RELEASE_SHA=original["git_sha"],
        FHD_EXPECTED_ARTIFACT_SHA256=original["sha256"],
    )
    result = subprocess.run(["bash", str(SCRIPT)], env=env, text=True, capture_output=True)
    assert result.returncode == 78
    assert "bound deployment target" in (tmp_path / "deploy.log").read_text(encoding="utf-8")
    assert identity.read_text(encoding="utf-8") == "previous-release"


def test_auto_update_trusts_only_ledger_approval_not_env_or_manifest() -> None:
    auto_update = SCRIPT.read_text(encoding="utf-8")
    bridge = AUTONOMY_BRIDGE.read_text(encoding="utf-8")

    for source in (auto_update, bridge):
        assert "FHD_AUTONOMY_APPROVED_BY" not in source
        assert "FHD_AUTONOMY_APPROVAL_ID" not in source
    assert 'doc.get("autonomy_approval")' not in auto_update
    assert "get_action_state(action_id)" in auto_update
    assert 'approval.get("state") == "approved"' in auto_update
    assert '"approval_source": "autonomy_approval_ledger"' in auto_update
    assert "complete_action(" in auto_update
    assert 'success=outcome == "executed"' in auto_update


def test_stable_auto_update_cron_auto_approves_release_without_ledger_pending(
    tmp_path: Path,
) -> None:
    _, manifest, env = _runtime(tmp_path)
    env.pop("XCAGI_AUTONOMY_HIGH_RISK_POLICY", None)
    manifest.write_text(json.dumps(_manifest(approved=False)), encoding="utf-8")

    result = subprocess.run(["bash", str(SCRIPT)], env=env, text=True, capture_output=True)

    assert result.returncode == 1
    log = (tmp_path / "deploy.log").read_text(encoding="utf-8")
    assert "autonomy_guard 已批准稳定通道发布" in log
    assert '"decision": "auto_approve"' in log
    assert '"risk_level": "high"' in log
    assert "artifact 不存在" in log
    ledger = tmp_path / "autonomy" / "autonomy-approval-ledger.jsonl"
    assert not ledger.exists() or "pending_approval" not in ledger.read_text(encoding="utf-8")


@pytest.mark.parametrize("fail_first", [False, True])
def test_successful_cron_deploy_settles_preexisting_pending_release(
    tmp_path: Path, fail_first: bool
) -> None:
    deploy_root, manifest, env = _runtime(tmp_path)
    env.pop("XCAGI_AUTONOMY_HIGH_RISK_POLICY", None)
    env["XCAGI_AUTONOMY_APPROVAL_LEDGER_PATH"] = str(
        tmp_path / "autonomy" / "autonomy-approval-ledger.jsonl"
    )
    git_sha = "a" * 40
    archive = tmp_path / "candidate.tar.gz"
    archive.write_bytes(b"hash-verified release bytes")
    manifest.write_text(
        json.dumps(
            {
                **_manifest(approved=False),
                "artifact": archive.name,
                "git_sha": git_sha,
                "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
            }
        ),
        encoding="utf-8",
    )
    dr_sync = tmp_path / "dr-sync.sh"
    dr_sync.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    dr_sync.chmod(0o755)
    env["FHD_DR_SYNC_SCRIPT"] = str(dr_sync)
    ledger_env = {
        **env,
        "PYTHONPATH": str(FHD_ROOT),
        "XCAGI_AUTONOMY_HIGH_RISK_POLICY": "require_human",
    }
    requested = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from app.application.autonomy.approval_resume import request_action; "
                f"request_action('apply_release_to_cvm', action_id='release:{git_sha}')"
            ),
        ],
        cwd=FHD_ROOT,
        env=ledger_env,
        text=True,
        capture_output=True,
    )
    assert requested.returncode == 0, requested.stderr
    apply_script = deploy_root / "scripts" / "deploy" / "fhd-apply-release.sh"
    apply_script.write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        "test \"$FHD_GIT_SHA\" = '" + git_sha + "'\n"
        "printf '%s' \"$FHD_GIT_SHA\" > \"$FHD_DEPLOY_ROOT/.deploy-git-sha\"\n",
        encoding="utf-8",
    )
    apply_script.chmod(0o755)
    deployed_script = deploy_root / "scripts" / "deploy" / "fhd-auto-update.sh"
    shutil.copy2(SCRIPT, deployed_script)
    shutil.copy2(
        FHD_ROOT / "scripts" / "deploy" / "lib" / "dora_event.sh",
        deploy_root / "scripts" / "deploy" / "lib" / "dora_event.sh",
    )

    if fail_first:
        original_apply = apply_script.read_text(encoding="utf-8")
        apply_script.write_text("#!/bin/sh\nexit 17\n", encoding="utf-8")
        failed = subprocess.run(["bash", str(deployed_script)], env=env, capture_output=True)
        assert failed.returncode == 17, failed.stderr
        ledger = Path(ledger_env["XCAGI_AUTONOMY_APPROVAL_LEDGER_PATH"])
        failure = json.loads(ledger.read_text(encoding="utf-8").splitlines()[-1])
        assert failure["state"] == "execution_failed"
        apply_script.write_text(original_apply, encoding="utf-8")

    result = subprocess.run(
        ["bash", str(deployed_script)], env=env, text=True, capture_output=True, errors="replace"
    )

    assert result.returncode == 0, result.stderr
    state = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from app.application.autonomy.approval_resume import get_action_state; "
                f"row=get_action_state('release:{git_sha}'); "
                "assert row['state'] == 'executed', row; "
                "assert row['approval_mode'] == 'automatic', row"
            ),
        ],
        cwd=FHD_ROOT,
        env=ledger_env,
        text=True,
        capture_output=True,
    )
    assert state.returncode == 0, state.stderr
    if fail_first:
        settled = json.loads(ledger.read_text(encoding="utf-8").splitlines()[-1])
        assert settled["retry_of_failed_at"] == failure["execution_failed_at"]
    log = (tmp_path / "deploy.log").read_text(encoding="utf-8")
    assert "tarball 自动更新完成" in log


def test_stable_auto_update_accepts_exact_ledger_approval(tmp_path: Path) -> None:
    _, manifest, env = _runtime(tmp_path)
    manifest.write_text(json.dumps(_manifest(approved=False)), encoding="utf-8")
    approval = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from app.application.autonomy.approval_resume import request_action, resume_action; "
                "request_action('apply_release_to_cvm', action_id='release:abc123'); "
                "resume_action('release:abc123', approver='42433422', "
                "approval_id='run-42', defer_execution=True)"
            ),
        ],
        cwd=FHD_ROOT,
        env={**env, "PYTHONPATH": str(FHD_ROOT)},
        text=True,
        capture_output=True,
    )
    assert approval.returncode == 0, approval.stderr

    result = subprocess.run(["bash", str(SCRIPT)], env=env, text=True, capture_output=True)

    assert result.returncode == 1
    log = (tmp_path / "deploy.log").read_text(encoding="utf-8")
    assert "autonomy_guard 已批准稳定通道发布" in log
    assert "artifact 不存在" in log


def test_auto_update_prefers_bundled_dr_sync_for_immutable_release(
    tmp_path: Path,
) -> None:
    deploy_root, manifest, env = _runtime(tmp_path)
    sync_script = deploy_root / "scripts" / "deploy" / "xcmax-release-sync.sh"
    sync_script.parent.mkdir(parents=True, exist_ok=True)
    sync_script.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$*" > "$SYNC_MARKER"\n',
        encoding="utf-8",
    )
    sync_script.chmod(0o755)
    marker = tmp_path / "sync-marker"
    artifact_sha = "0" * 64
    git_sha = "a" * 40
    (deploy_root / ".deploy-sha256").write_text(artifact_sha, encoding="utf-8")
    manifest.write_text(
        json.dumps(
            {
                "admin_console_sha256": "1" * 64,
                "artifact": "already-live.tar.gz",
                "channel": "stable",
                "deploy_mode": "tarball",
                "git_sha": git_sha,
                "sha256": artifact_sha,
                "version": "test",
            }
        ),
        encoding="utf-8",
    )

    result = subprocess.run(
        ["bash", str(SCRIPT)],
        env={**env, "SYNC_MARKER": str(marker)},
        text=True,
        capture_output=True,
    )

    assert result.returncode == 0, result.stderr
    assert marker.read_text(encoding="utf-8").strip() == (f"--component fhd --sha {git_sha}")


def test_stable_auto_update_rejects_untrusted_manifest_approval(tmp_path: Path) -> None:
    _, manifest, env = _runtime(tmp_path)
    manifest.write_text(json.dumps(_manifest(approved=True)), encoding="utf-8")
    result = subprocess.run(["bash", str(SCRIPT)], env=env, text=True, capture_output=True)
    assert result.returncode == 77
    log = (tmp_path / "deploy.log").read_text(encoding="utf-8")
    assert "autonomy_guard 拒绝稳定通道发布" in log
    assert "artifact 不存在" not in log


def test_official_release_flag_alone_cannot_authorize_unbound_archive(tmp_path: Path) -> None:
    _, manifest, env = _runtime(tmp_path)
    archive = tmp_path / "candidate.tar.gz"
    archive.write_bytes(b"isolated candidate")
    doc = {**_manifest(approved=False), "artifact": archive.name, "git_sha": "a" * 40,
           "sha256": hashlib.sha256(archive.read_bytes()).hexdigest()}
    manifest.write_text(json.dumps(doc), encoding="utf-8")
    result = subprocess.run([ "bash", str(SCRIPT)], env={**env, "FHD_OFFICIAL_MAIN_RELEASE": "1",
                            "FHD_EXPECTED_RELEASE_SHA": "", "FHD_EXPECTED_ARTIFACT_SHA256": ""},
                            text=True, capture_output=True)
    assert result.returncode == 77
    assert "official release lacks verified root" in (tmp_path / "deploy.log").read_text()


def test_rejected_stable_candidate_is_not_reopened_by_cron(tmp_path: Path) -> None:
    deploy_root, manifest, env = _runtime(tmp_path)
    manifest.write_text(json.dumps(_manifest(approved=False)), encoding="utf-8")
    identity = deploy_root / ".deploy-git-sha"
    identity.write_text("previous-release", encoding="utf-8")
    ledger_env = {**env, "PYTHONPATH": str(FHD_ROOT)}
    approval = subprocess.run(
        [sys.executable, "-c", (
            "from app.application.autonomy.approval_resume import request_action, reject_action; "
            "request_action('apply_release_to_cvm', action_id='release:abc123'); "
            "reject_action('release:abc123', approver='42433422', reason='withdrawn')"
        )],
        cwd=FHD_ROOT, env=ledger_env, text=True, capture_output=True,
    )
    assert approval.returncode == 0, approval.stderr
    for _ in range(2):
        result = subprocess.run(["bash", str(SCRIPT)], env=env, text=True, capture_output=True)
        assert result.returncode == 77
    assert identity.read_text(encoding="utf-8") == "previous-release"
    state = subprocess.run(
        [sys.executable, "-c", (
            "from app.application.autonomy.approval_resume import get_action_state; "
            "assert get_action_state('release:abc123')['state'] == 'rejected'"
        )],
        cwd=FHD_ROOT, env=ledger_env, text=True, capture_output=True,
    )
    assert state.returncode == 0, state.stderr
    log = (tmp_path / "deploy.log").read_text(encoding="utf-8")
    assert "autonomy_guard 拒绝稳定通道发布" in log
    assert "artifact 不存在" not in log
