"""Malformed employee manifest isolation in the existing scheduler."""

import json
import sys

import pytest

from app.application.employee_runtime import scheduler
from app.mod_sdk import product_plane


def _manifest(employee_id):
    return json.dumps({
        "id": employee_id,
        "employee_config_v2": {"metadata": {"schedule": {"enabled": True, "hour": 9}}},
    }).encode()


@pytest.mark.parametrize("kind", ["integer", "nesting"])
@pytest.mark.parametrize("bad_first", [True, False])
def test_manifest_decoder_failure_isolated(tmp_path, monkeypatch, kind, bad_first):
    if kind == "integer":
        old_limit = sys.get_int_max_str_digits()
        sys.set_int_max_str_digits(4300)
        try:
            _check_isolation(tmp_path, monkeypatch, b'{"extra":' + b'9' * 5000 + b'}',
                             ValueError, bad_first)
        finally:
            sys.set_int_max_str_digits(old_limit)
    else:
        depth = max(10000, sys.getrecursionlimit() * 2)
        _check_isolation(tmp_path, monkeypatch, b'{"extra":' + b'[' * depth + b'0' +
                         b']' * depth + b'}', RecursionError, bad_first)


@pytest.mark.parametrize("bad_id", ["bad-\ud800", "bad-\udc00", "bad-\udcff"])
@pytest.mark.parametrize("bad_first", [True, False])
def test_manifest_invalid_unicode_identity_isolated(tmp_path, monkeypatch, bad_id, bad_first):
    payload = _manifest(bad_id)
    assert json.loads(payload)["id"] == bad_id
    _check_isolation(tmp_path, monkeypatch, payload, None, bad_first, healthy_id="正常员工")


def _check_isolation(root, monkeypatch, payload, error, bad_first, healthy_id="healthy"):
    if error is not None:
        # Verify that this interpreter actually rejects the chosen JSON.
        with pytest.raises(error):
            json.loads(payload)
    bad, healthy, denied = (root / name for name in ("bad", "healthy", "denied"))
    for directory, content in ((bad, payload), (healthy, _manifest(healthy_id)),
                               (denied, _manifest("denied"))):
        directory.mkdir()
        (directory / "manifest.json").write_bytes(content)
    original_iterdir = type(root).iterdir
    order = [bad, healthy, denied] if bad_first else [healthy, denied, bad]
    monkeypatch.setattr(type(root), "iterdir", lambda path: iter(order) if path == root
                        else original_iterdir(path))
    monkeypatch.setattr(scheduler, "_employees_root", lambda: root)
    monkeypatch.setattr(scheduler, "_jobs", {})
    monkeypatch.setenv("MODSTORE_EMPLOYEE_AUTO_CRON_ENABLED", "1")
    monkeypatch.setenv("MODSTORE_DAILY_ORCHESTRATOR_ENABLED", "1")
    monkeypatch.setenv(f"MODSTORE_EMPLOYEE_CRON_{healthy_id.upper()}_ENABLED", "1")
    monkeypatch.setenv("MODSTORE_EMPLOYEE_CRON_BAD_ENABLED", "1")
    monkeypatch.setattr(product_plane, "automatic_employee_runtime_enabled", lambda: True)
    admitted = []

    def allowed(pack, manifest):
        admitted.append(pack)
        return pack != "denied"

    monkeypatch.setattr(product_plane, "employee_pack_allowed_in_runtime", allowed)
    with scheduler._lock:
        scheduler._ensure_jobs_locked()
    assert set(scheduler._jobs) == {"daily-orchestrator", healthy_id}
    slot = scheduler._jobs[healthy_id].next_run_at
    scheduler.refresh_employee_scheduler_jobs()
    assert set(scheduler._jobs) == {"daily-orchestrator", healthy_id}
    assert scheduler._jobs[healthy_id].next_run_at == slot
    assert ("bad" in admitted) == (error is None)
    assert "denied" in admitted
    assert (bad / "manifest.json").read_bytes() == payload
    assert (healthy / "manifest.json").read_bytes() == _manifest(healthy_id)
    # Repair only the temporary fixture; normal admission must still apply.
    (bad / "manifest.json").write_bytes(_manifest("bad"))
    scheduler.refresh_employee_scheduler_jobs()
    assert set(scheduler._jobs) == {"daily-orchestrator", healthy_id, "bad"}
    assert "bad" in admitted


@pytest.mark.parametrize("timezone", ["Invalid/Zone", "", None, 9, True, {}, [], " Asia/Tokyo ", "../UTC", "\x00", "\ud800"])
@pytest.mark.parametrize("bad_first", [True, False])
def test_manifest_explicit_timezone_isolated(tmp_path, monkeypatch, timezone, bad_first):
    data = json.loads(_manifest("bad"))
    data["employee_config_v2"]["metadata"]["schedule"]["timezone"] = timezone
    _check_isolation(tmp_path, monkeypatch, json.dumps(data).encode(), None, bad_first)


@pytest.mark.parametrize("field", ["task", "description", "depends_on"])
@pytest.mark.parametrize("bad_first", [True, False])
def test_manifest_invalid_plan_digest_isolated(tmp_path, monkeypatch, field, bad_first):
    data = json.loads(_manifest("bad"))
    schedule = data["employee_config_v2"]["metadata"]["schedule"]
    if field == "description":
        data[field] = "\ud800"
    else:
        schedule[field] = ["\ud800"] if field == "depends_on" else "\ud800"
    _check_isolation(tmp_path, monkeypatch, json.dumps(data).encode(), None, bad_first)
