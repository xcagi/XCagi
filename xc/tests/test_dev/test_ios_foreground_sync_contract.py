"""The iOS target drains pre-upgrade jobs until it has a host-backed background worker."""

import plistlib
from pathlib import Path


def test_ios_drains_pending_background_sync_without_claiming_delivery():
    runner = Path(__file__).resolve().parents[2] / "mobile-flutter-poc" / "ios" / "Runner"
    delegate = (runner / "AppDelegate.swift").read_text(encoding="utf-8")
    with (runner / "Info.plist").open("rb") as stream:
        identifiers = plistlib.load(stream)["BGTaskSchedulerPermittedIdentifiers"]
    assert "com.xcagi.mobile.sync" in identifiers
    assert 'backgroundSyncTaskId = "com.xcagi.mobile.sync"' in delegate
    assert "forTaskWithIdentifier: Self.backgroundSyncTaskId" in delegate
    assert "cancel(taskRequestWithIdentifier: Self.backgroundSyncTaskId)" in delegate
    assert "BGAppRefreshTaskRequest(" not in delegate
    assert delegate.count("setTaskCompleted(") == 1
    assert "task.setTaskCompleted(success: false)" in delegate
    assert '["platform": "ios", "available": false, "mode": "foreground_only"]' in delegate
