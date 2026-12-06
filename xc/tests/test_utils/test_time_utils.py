"""app.utils.time — UTC 辅助函数。"""

from datetime import UTC, datetime

import pytest

from app.utils import time as utc_time
from app.utils.time import utc_now_iso, utc_now_iso_z, utc_now_naive


def test_utc_now_naive_is_naive():
    dt = utc_now_naive()
    assert dt.tzinfo is None


def test_utc_now_iso_z_ends_with_z():
    s = utc_now_iso_z()
    assert s.endswith("Z")
    assert "+00:00" not in s


@pytest.mark.parametrize("microsecond", [0, 1, 123456])
def test_utc_formats_preserve_existing_receipt_contract(monkeypatch, microsecond):
    fixed = datetime(2026, 12, 6, 6, 30, 0, microsecond, tzinfo=UTC)

    class FixedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz is UTC
            return fixed

    monkeypatch.setattr(utc_time, "datetime", FixedClock)
    assert utc_now_iso() == fixed.isoformat()
    assert utc_now_iso_z(timespec="auto") == fixed.isoformat().replace("+00:00", "Z")
    assert utc_now_iso_z() == "2026-12-06T06:30:00Z"
    assert utc_now_naive() == fixed.replace(tzinfo=None)


def test_utc_receipt_entrypoints_share_authority():
    from app.application.agent_orchestrator import run_model_support
    from app.application.group_chat import employee_registry
    from app.application.super_employee import common
    from app.domain.neuro.cognition import plan_graph_log
    from app.domain.neuro.evolution import self_reflection
    from app.domain.shared_services import state
    from app.infrastructure.six_line import event_route_loader

    assert run_model_support.utc_now_iso is utc_now_iso
    assert common._utc_now is utc_now_iso
    assert event_route_loader.utc_now_iso is utc_now_iso
    assert employee_registry._utc_now is utc_now_iso
    assert plan_graph_log._utc_now is utc_now_iso
    assert self_reflection._utc_now is utc_now_iso
    assert state._utc_now is utc_now_iso
    before = datetime.now(UTC)
    receipts = (
        run_model_support.utc_now_iso(),
        common._utc_now(),
        event_route_loader.utc_now_iso(),
        employee_registry._utc_now(),
        plan_graph_log._utc_now(),
        self_reflection._utc_now(),
        state._utc_now(),
    )
    after = datetime.now(UTC)
    for receipt in receipts:
        assert receipt.endswith("+00:00")
        assert before <= datetime.fromisoformat(receipt) <= after
