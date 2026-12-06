"""Exercise the packaged native sandbox without using account or model credentials."""

import shlex
import subprocess
import sys

import pytest

from app.application.super_employee.engineering import run_engineering, verify_engineering


@pytest.mark.skipif(sys.platform != "darwin", reason="requires the macOS sandbox")
def test_registered_project_check_runs_inside_native_sandbox(tmp_path, monkeypatch):
    from codex_cli_bin import bundled_codex_path

    repo = tmp_path / "project"
    repo.mkdir()
    original = tmp_path / "outside.txt"
    original.write_text("original")
    probe = (
        "from pathlib import Path\n"
        f"outside = Path({str(original)!r})\n"
        "try:\n    outside.write_text('changed')\n"
        "except PermissionError:\n    pass\n"
        "else:\n    raise AssertionError('outside the approved workspace was writable')\n"
        "assert Path('tracked.txt').read_text() == 'inside'\n"
        "print('native macOS check passed')\n"
    )
    (repo / "check.py").write_text(probe)
    (repo / "tracked.txt").write_text("inside")
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Acceptance",
            "-c",
            "user.email=ci@example.invalid",
            "commit",
            "-m",
            "baseline",
        ],
        cwd=repo,
        check=True,
    )
    monkeypatch.setenv("XCMAX_REPO_ROOT", str(repo))
    monkeypatch.setenv("XCMAX_CODEX_CLI_PATH", str(bundled_codex_path()))
    monkeypatch.setenv(
        "XCMAX_ENGINEERING_VERIFY_CMD", shlex.join([sys.executable, "-I", "check.py"])
    )

    options = {
        "workspace_id": "xcmax",
        "request_id": "mac-check",
        "operation": "verify",
        "publish": False,
    }
    result = run_engineering(task="验证现有提交", **options)
    assert result["success"], result
    assert result["commit"] == result["base_commit"]
    assert verify_engineering(result=result, **options)
    assert original.read_text() == "original"
