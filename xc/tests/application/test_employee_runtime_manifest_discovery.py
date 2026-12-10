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


def _check_isolation(root, monkeypatch, payload, error, bad_first):
    # Verify that this interpreter actually rejects the chosen JSON.
    with pytest.raises(error):
        json.loads(payload)
    bad, healthy, denied = (root / name for name in ("bad", "healthy", "denied"))
    for directory, content in ((bad, payload), (healthy, _manifest("healthy")),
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
    monkeypatch.setenv("MODSTORE_EMPLOYEE_CRON_HEALTHY_ENABLED", "1")
    monkeypatch.setenv("MODSTORE_EMPLOYEE_CRON_BAD_ENABLED", "1")
    monkeypatch.setattr(product_plane, "automatic_employee_runtime_enabled", lambda: True)
    admitted = []

    def allowed(pack, manifest):
        admitted.append(pack)
        return pack != "denied"

    monkeypatch.setattr(product_plane, "employee_pack_allowed_in_runtime", allowed)
    with scheduler._lock:
        scheduler._ensure_jobs_locked()
    assert set(scheduler._jobs) == {"daily-orchestrator", "healthy"}
    slot = scheduler._jobs["healthy"].next_run_at
    scheduler.refresh_employee_scheduler_jobs()
    assert set(scheduler._jobs) == {"daily-orchestrator", "healthy"}
    assert scheduler._jobs["healthy"].next_run_at == slot
    assert "bad" not in admitted and "denied" in admitted
    assert (bad / "manifest.json").read_bytes() == payload
    assert (healthy / "manifest.json").read_bytes() == _manifest("healthy")
    # Repair only the temporary fixture; normal admission must still apply.
    (bad / "manifest.json").write_bytes(_manifest("bad"))
    scheduler.refresh_employee_scheduler_jobs()
    assert set(scheduler._jobs) == {"daily-orchestrator", "healthy", "bad"}
    assert "bad" in admitted
