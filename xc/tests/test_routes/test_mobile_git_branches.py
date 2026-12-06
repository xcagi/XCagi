"""The packaged mobile branch picker uses the standalone project or the configured remote."""

import subprocess
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.fastapi_routes import mobile_api_extensions as mobile
from app.fastapi_routes.mobile_extensions import routes_ai_groups


@pytest.mark.parametrize("override", [None, "XCMAX_GIT_REMOTE_URL", "FHD_GIT_REMOTE_URL"])
def test_packaged_mobile_lists_the_selected_remote(override, tmp_path, monkeypatch):
    remote = tmp_path / "repository"
    subprocess.run(["git", "init", "-q", "-b", "main", remote], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            remote,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgSign=false",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "initial",
        ],
        check=True,
    )
    subprocess.run(["git", "-C", remote, "branch", "employee-work"], check=True)
    for key in ("XCMAX_GIT_REMOTE_URL", "FHD_GIT_REMOTE_URL"):
        monkeypatch.delenv(key, raising=False)
    # Git performs a real ls-remote. Only the expected URL is mapped to the local fixture.
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    if override:
        monkeypatch.setenv(override, remote.as_uri())
    else:
        monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
        monkeypatch.setenv("GIT_CONFIG_KEY_0", f"url.{remote.as_uri()}.insteadOf")
        monkeypatch.setenv("GIT_CONFIG_VALUE_0", "https://github.com/xcagi/XCagi.git")
    monkeypatch.setattr(routes_ai_groups, "_mobile_git_repo_root", lambda: None)
    app = FastAPI()
    app.include_router(mobile.extension_router, prefix="/api/mobile/v1")
    app.dependency_overrides[mobile.get_mobile_user] = lambda: SimpleNamespace(
        id=7, role="enterprise", is_active=True
    )
    with TestClient(app) as client:
        result = client.get("/api/mobile/v1/git/branches")
    assert result.status_code == 200
    assert result.json()["data"]["branches"] == [
        {"name": "main", "current": False, "remote": True},
        {"name": "employee-work", "current": False, "remote": True},
    ]
