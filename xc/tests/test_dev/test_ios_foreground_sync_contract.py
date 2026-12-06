"""Bind the iOS scheduling policy to the shipped bundle and the existing mobile host API."""

import plistlib
from pathlib import Path


def test_ios_background_refresh_bundle_and_host_contract():
    project = Path(__file__).resolve().parents[2]
    ios = project / "mobile-flutter-poc" / "ios"
    runner = ios / "Runner"
    config = plistlib.loads((runner / "Info.plist").read_bytes())
    assert "fetch" in config["UIBackgroundModes"]
    identifier, = config["BGTaskSchedulerPermittedIdentifiers"]
    worker = (runner / "HostBackgroundRefresh.swift").read_text(encoding="utf-8")
    assert f'taskId = "{identifier}"' in worker
    assert "HostBackgroundRefresh.swift in Sources" in (ios / "Runner.xcodeproj/project.pbxproj").read_text()
    assert "hostRefresh.register()" in (runner / "AppDelegate.swift").read_text()
    assert 'request.httpMethod = "GET"' in worker
    assert 'appendingPathComponent("api/mobile/v1/auth/session/validate")' in worker
    assert '@router.get("/auth/session/validate"' in (project / "app/fastapi_routes/mobile_api.py").read_text()
    assert 'task.setTaskCompleted(success: outcome == "host_session_valid")' in worker
