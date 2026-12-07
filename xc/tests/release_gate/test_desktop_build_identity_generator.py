from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest


def _module():
    script = (
        Path(__file__).resolve().parents[2]
        / "scripts"
        / "package"
        / "generate-desktop-build-info.py"
    )
    spec = importlib.util.spec_from_file_location("desktop_build_identity", script)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch):
    root = tmp_path / "checkout"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    for message in ("old", "current"):
        subprocess.run(
            ["git", "-C", str(root), "-c", "user.name=Test", "-c",
             "user.email=test@example.invalid", "commit", "-q", "--allow-empty", "-m", message],
            check=True,
        )

    def rev(ref: str) -> str:
        return subprocess.check_output(
            ["git", "-C", str(root), "rev-parse", ref], text=True
        ).strip()

    old, current = rev("HEAD^"), rev("HEAD")
    subprocess.run(["git", "-C", str(root), "checkout", "--detach", "-q", current], check=True)
    mod = _module()
    monkeypatch.setattr(mod, "ROOT", root)
    monkeypatch.delenv("XCAGI_BUILD_SHA", raising=False)
    monkeypatch.setenv("GITHUB_SHA", old)
    return mod, old, current


def test_desktop_identity_uses_exact_git_sha_and_release_id(tmp_path: Path, checkout) -> None:
    mod, _, sha = checkout
    output = tmp_path / "build-info.json"
    mod.write_build_info(version="1.0.0.1", git_sha=mod.resolve_git_sha(), output=output)
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["gitSha"] == sha
    assert payload["releaseId"] == f"xcagi-1.0.0.1-{sha}"
    assert mod.resolve_git_sha(sha) == sha


def test_desktop_identity_rejects_stale_explicit_and_environment_sha(checkout, monkeypatch):
    mod, old, current = checkout
    with pytest.raises(ValueError, match="differs from checked-out Git HEAD"):
        mod.resolve_git_sha(old)
    monkeypatch.setenv("XCAGI_BUILD_SHA", old)
    with pytest.raises(ValueError, match="differs from checked-out Git HEAD"):
        mod.resolve_git_sha(current)
    monkeypatch.setenv("XCAGI_BUILD_SHA", current)
    assert mod.resolve_git_sha() == current


@pytest.mark.parametrize("invalid", ["abc123", "b" * 64, "G" * 40])
def test_desktop_identity_rejects_non_git_sha(invalid: str, checkout) -> None:
    mod, _, _ = checkout
    with pytest.raises(ValueError, match="full Git SHA"):
        mod.resolve_git_sha(invalid)

def test_windows_installer_writes_same_release_identity() -> None:
    script = (
        Path(__file__).resolve().parents[2] / "scripts" / "package" / "build-installer.ps1"
    ).read_text(encoding="utf-8")
    assert "^[0-9a-fA-F]{40}$" in script
    assert '$releaseId = "xcagi-$Version-$buildSha"' in script
    assert "releaseId = $releaseId" in script
