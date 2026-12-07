import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.application.employee_runtime import scheduler_admission as admission
from app.domain.autonomy import audit_log


@pytest.fixture
def audit_paths(monkeypatch, tmp_path):
    monkeypatch.setenv("XCAGI_AUTONOMY_AUDIT_DB_PATH", str(tmp_path / "audit.db"))
    monkeypatch.setenv("XCAGI_AUTONOMY_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    return tmp_path


def test_discovery_receipts_keep_original_slot_through_concurrent_ticks(audit_paths, caplog):
    job = SimpleNamespace(job_id="daily", employee_id="worker")
    slot = datetime.now(UTC)
    with ThreadPoolExecutor(max_workers=4) as pool:
        receipts = list(pool.map(lambda _: admission.observe_discovery(job, slot, failed=True),
                                 range(4)))
    assert all(r["audit_status"] == "recorded" for r in receipts)
    assert sum("audit_id=" in record.message for record in caplog.records) == 1
    history = audit_log.list_autonomy_audit(limit=10)
    assert len(history) == 4 and len({r["action_id"] for r in history}) == 1
    assert len({r["metadata"]["first_seen_at"] for r in history}) == 1
    next_slot = slot + timedelta(days=1)
    receipt = admission.observe_discovery(job, next_slot, failed=False)
    row = audit_log.list_autonomy_audit(limit=1)[0]
    assert receipt["outcome"] == row["outcome"] == "discovery_restored"
    assert row["metadata"]["scheduled_for"] == slot.isoformat()
    assert admission.observe_discovery(job, next_slot, failed=False) == {"audit_status": "no_open_incident"}


def test_unwritable_discovery_audit_reports_unknown(audit_paths, monkeypatch):
    monkeypatch.setenv("XCAGI_AUTONOMY_AUDIT_DB_PATH", str(audit_paths))
    job = SimpleNamespace(job_id="daily", employee_id="worker")
    assert admission.observe_discovery(job, datetime.now(UTC), failed=True) == {"audit_status": "unknown"}

def test_restart_preserves_cooldown_and_sql_history(audit_paths, monkeypatch, caplog):
    slot = datetime(2026, 1, 8, tzinfo=UTC)
    job = SimpleNamespace(job_id="local-private-job", employee_id="local-private-employee")
    child = """
from datetime import UTC, datetime
from types import SimpleNamespace
from app.application.employee_runtime.scheduler_admission import observe_discovery
receipt = observe_discovery(SimpleNamespace(job_id="local-private-job", employee_id="local-private-employee"),
                            datetime(2026, 1, 8, tzinfo=UTC), failed=True)
assert receipt["audit_status"] == "recorded"
"""
    subprocess.run([sys.executable, "-c", child], check=True, env=os.environ.copy())
    first = audit_log.list_autonomy_audit(limit=1)[0]
    first_at = datetime.fromisoformat(first["timestamp"])

    class Clock(datetime):
        instant = first_at + timedelta(minutes=4)

        @classmethod
        def now(cls, tz=None):
            return cls.instant.astimezone(tz)

    monkeypatch.setattr(admission, "datetime", Clock)
    admission.observe_discovery(job, slot, failed=True)
    assert not caplog.records
    Clock.instant = first_at + timedelta(minutes=5)
    admission.observe_discovery(job, slot, failed=True)
    assert sum("audit_id=" in r.message for r in caplog.records) == 1
    assert "local-private" not in (audit_paths / "audit.jsonl").read_text()
