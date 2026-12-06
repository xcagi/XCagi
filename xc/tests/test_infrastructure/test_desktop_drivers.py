"""Desktop automation: persisted app profiles and the permission-aware macOS driver."""

from __future__ import annotations

import json
import subprocess
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.application.computer_use import ComputerUseService
from app.desktop_automation import drivers
from app.desktop_automation.drivers import MacDriver


class FakeMac(MacDriver):
    def __init__(self, available: bool = True, running: bool = True) -> None:
        self.available, self.running, self.calls = available, running, []

    def is_available(self) -> bool:
        return self.available

    def accessibility_trusted(self) -> bool:
        return False

    def _run(self, *argv: str) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        out = "true" if self.running else "false"
        return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")


@pytest.fixture
def svc(tmp_path):
    fake = FakeMac()
    return ComputerUseService(tmp_path, profile_path=tmp_path / "profiles.json", driver=fake), fake


def test_mac_driver_availability_follows_platform(monkeypatch) -> None:
    monkeypatch.setattr(drivers.platform, "system", lambda: "Linux")
    assert MacDriver().is_available() is False


def test_profiles_persist_and_reject_unsafe_identifiers(svc, tmp_path) -> None:
    service, _fake = svc
    assert service.register_profile({"app_id": "Bad Id"})["success"] is False
    bad = service.register_profile({"app_id": "calc", "mac_bundle_id": 'x"; do shell script "id'})
    assert bad["success"] is False
    ok = service.register_profile(
        {"app_id": "calc", "name": "计算器", "mac_bundle_id": "com.apple.calculator"}
    )
    assert ok["success"] is True
    reloaded = ComputerUseService(tmp_path, profile_path=tmp_path / "profiles.json", driver=FakeMac())
    assert reloaded.get_profile("calc") == ok["profile"]


def test_status_reads_the_registered_app_without_launching(svc):
    service, driver = svc
    body = {"app_id": "calculator"}
    context = {"user_id": "7"}
    assert service.invoke("open_app", body, context)["success"] is False
    assert driver.calls == []
    assert service.invoke("app_status", body, context)["running"] is True
    assert len(driver.calls) == 1 and driver.calls[0][0] == "osascript"
    assert service.invoke("app_status", {"app_id": "missing"}, context)["success"] is False
    driver.available = False
    assert service.invoke("app_status", body, context)["success"] is False


def test_failed_process_probe_does_not_confirm_app_stopped(svc, monkeypatch):
    service, driver = svc
    monkeypatch.setattr(driver, "_run", lambda *argv: subprocess.CompletedProcess(argv, 1, "", ""))
    result = service.invoke("app_status", {"app_id": "calculator"}, {"user_id": "7"})
    assert result["success"] is False and "running" not in result


def test_old_profile_file_and_concurrent_registrations_are_preserved(tmp_path):
    profile_path = tmp_path / "desktop_automation_profiles.json"
    original = {"app_id": "existing", "name": "旧档案", "mac_bundle_id": "com.example.Old"}
    profile_path.write_text(json.dumps({"existing": original}), encoding="utf-8")

    def register(app_id):
        service = ComputerUseService(tmp_path, profile_path=profile_path)
        return service.register_profile({"app_id": app_id})

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(register, ["first", "second", "third", "fourth"]))
    assert all(result["success"] for result in results)
    registered = json.loads(profile_path.read_text(encoding="utf-8"))
    assert registered["existing"] == original
    assert set(registered) == {"existing", "first", "second", "third", "fourth"}


@pytest.mark.parametrize("damaged", [b"{", b"[]", b'{"bad":{"app_id":"other"}}'])
def test_damaged_profile_registry_is_preserved(tmp_path, damaged):
    path = tmp_path / "desktop_automation_profiles.json"
    path.write_bytes(damaged)
    service = ComputerUseService(tmp_path, profile_path=path)
    assert service.register_profile({"app_id": "new"})["error_code"] == "desktop_profiles_unavailable"
    assert service.invoke("list", {}, {"user_id": "7"})["error_code"] == "desktop_profiles_unavailable"
    assert path.read_bytes() == damaged
