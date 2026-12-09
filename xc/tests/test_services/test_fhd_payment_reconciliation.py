"""Period reconciliation over the local model-payment order store."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from app.domain.shared_services.fhd_payment_reconciliation import (
    _parse_dt,
    compute_fhd_period_snapshot,
)
from app.services import reconciliation_scheduler as scheduler

NOW = datetime.now(UTC)


def _order(no: str, status: str, created: datetime, **extra) -> dict:
    return {
        "out_trade_no": no,
        "status": status,
        "amount_cents": 990,
        "created_at": created.isoformat(),
        **extra,
    }


@pytest.fixture(params=["MODEL_PAYMENT_ORDER_STORE_PATH", "XCAGI_DATA_DIR"])
def store(tmp_path, monkeypatch, request):
    path = tmp_path / "data" / "model_payment_orders.json"
    monkeypatch.delenv("MODEL_PAYMENT_ORDER_STORE_PATH", raising=False)
    monkeypatch.setenv(request.param, str(path if request.param.startswith("MODEL") else tmp_path))
    path.parent.mkdir()
    orders = [
        _order("ok", "paid", NOW - timedelta(hours=2), trade_no="T1", paid_at=NOW.isoformat()),
        _order("no-trade", "paid", NOW - timedelta(hours=3)),
        _order("stale", "pending_payment", NOW - timedelta(hours=30)),
        _order("fresh", "pending_payment", NOW - timedelta(minutes=5)),
        _order("old", "paid", NOW - timedelta(days=9), trade_no="T0", paid_at=NOW.isoformat()),
    ]
    path.write_text(
        json.dumps({"orders": {o["out_trade_no"]: o for o in orders}}), encoding="utf-8"
    )
    return path


def test_parse_dt_accepts_utc_suffix_and_rejects_garbage() -> None:
    assert _parse_dt("2026-01-15T10:30:00Z") == datetime(2026, 1, 15, 10, 30, tzinfo=UTC)
    assert _parse_dt("not-a-date") is None and _parse_dt(None) is None


def test_snapshot_totals_period_orders_and_flags_anomalies(store) -> None:
    snap = compute_fhd_period_snapshot(NOW - timedelta(days=2), NOW)
    assert {o["out_trade_no"] for o in snap["orders"]} == {"ok", "no-trade", "stale", "fresh"}
    assert snap["totals"] == {
        "paid": {"count": 2, "amount_cents": 1980},
        "pending_payment": {"count": 2, "amount_cents": 1980},
    }
    assert {a["out_trade_no"] for a in snap["anomalies"]} == {"no-trade", "stale"}


def test_full_cycle_persists_last_run_and_next_cycle_starts_from_it(store) -> None:
    assert scheduler.get_reconciliation_status()["last_run"] is None
    preview = scheduler.run_reconciliation_preview_cycle()
    assert preview["preview"] and preview["dry_run"] and preview["order_count"] == 3
    assert scheduler.get_reconciliation_status()["last_run"] is None

    first = scheduler.run_reconciliation_full_cycle()
    assert first["dry_run"] is False and first["order_count"] == 3
    assert scheduler.get_reconciliation_status()["last_run"]["period_end"] == first["period_end"]
    second = scheduler.run_reconciliation_full_cycle()
    assert second["period_start"] == first["period_end"] and second["order_count"] == 0


@pytest.mark.parametrize(
    "raw",
    [
        b'{"last_run":',
        b"[]",
        b"{}",
        b'{"last_run":{"period_end":"invalid"}}',
        b'{"last_run":{"period_end":123}}',
        b'{"last_run":"bad"}',
        json.dumps({"last_run": {"period_end": (NOW + timedelta(days=1)).isoformat()}}).encode(),
    ],
    ids=["truncated", "array", "empty", "invalid-date", "wrong-type", "bad-run", "future"],
)
def test_invalid_checkpoint_is_not_reset_or_overwritten(store, tmp_path, monkeypatch, raw):
    path = tmp_path / "reconciliation_state.json"
    monkeypatch.setattr(scheduler, "_state_path", lambda: path)
    path.write_bytes(raw)

    status = scheduler.get_reconciliation_status()
    preview = scheduler.run_reconciliation_preview_cycle()
    full = scheduler.run_reconciliation_full_cycle()
    for receipt in (status, preview, full):
        assert receipt["success"] is False
        assert receipt["error"] == "reconciliation_state_unreadable"
    assert path.read_bytes() == raw
    assert not path.with_suffix(".json.tmp").exists()

    path.unlink()
    first = scheduler.run_reconciliation_full_cycle()
    assert first["success"] is True and first["order_count"] == 3
    assert (
        json.loads(path.read_text(encoding="utf-8"))["last_run"]["period_end"]
        == first["period_end"]
    )
    second = scheduler.run_reconciliation_full_cycle()
    assert second["period_start"] == first["period_end"] and second["order_count"] == 0


def test_unreadable_checkpoint_preserves_original(store, tmp_path, monkeypatch):
    path = tmp_path / "reconciliation_state.json"
    monkeypatch.setattr(scheduler, "_state_path", lambda: path)
    assert scheduler.run_reconciliation_full_cycle()["success"] is True
    raw = path.read_bytes()
    read_text = type(path).read_text

    def deny_checkpoint(self, *args, **kwargs):
        if self == path:
            raise PermissionError("isolated checkpoint read denied")
        return read_text(self, *args, **kwargs)

    monkeypatch.setattr(type(path), "read_text", deny_checkpoint)
    assert scheduler.get_reconciliation_status()["success"] is False
    assert scheduler.run_reconciliation_full_cycle()["success"] is False
    assert path.read_bytes() == raw


def test_late_payments_and_refunds_across_persisted_cycles(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from app.infrastructure.payment import order_store

    checkpoint = tmp_path / "reconciliation_state.json"
    monkeypatch.setattr(scheduler, "_state_path", lambda: checkpoint)
    monkeypatch.setenv("MODEL_PAYMENT_ORDER_STORE_PATH", str(tmp_path / "orders.json"))
    start = datetime(2026, 12, 1, 10, tzinfo=UTC)

    class Clock(datetime):
        instant = start

        @classmethod
        def now(cls, tz=None):
            return cls.instant.astimezone(tz)

    monkeypatch.setattr(scheduler, "datetime", Clock)
    monkeypatch.setattr(order_store, "_utc_iso", lambda: Clock.instant.isoformat())
    for number in ("late", "refund", "stale", "legacy"):
        order_store.record_checkout_pending(
            out_trade_no=number, plan_id="", amount_cents=990, amount_yuan="9.90"
        )

    def pay(number):
        return order_store.apply_notify_paid(
            out_trade_no=number, trade_no="test-" + number, total_amount="9.90"
        )[0]

    assert pay("refund") == "marked_paid"
    Clock.instant = start + timedelta(hours=1)
    first = scheduler.run_reconciliation_full_cycle()
    assert first["order_count"] == 4

    # Event exactly at the upper bound is reserved for the next cycle.
    assert pay("late") == "marked_paid"
    order_store.update_order_status(out_trade_no="legacy", status="refunded")
    for request, cents in (("r1", 400), ("r2", 590)):
        assert (
            order_store.reserve_refund_attempt(
                out_trade_no="refund", out_request_no=request, amount_cents=cents
            )[0]
            == "refund_reserved"
        )
        assert (
            order_store.confirm_refund_from_provider_query(
                out_trade_no="refund", out_request_no=request, amount_cents=cents
            )[0]
            == "refund_confirmed"
        )
    Clock.instant = start + timedelta(hours=25)
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.fastapi_routes.operations_line_api import router

    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        res = client.post("/api/operations-line/reconciliation/run", params={"dry_run": True})
        assert res.status_code == 200
        preview = res.json()["data"]
        assert "test-late" not in res.text
    assert preview["order_count"] == 0 and preview["totals"] == {}
    expected = {
        "payment_observed": {"count": 1, "amount_cents": 990},
        "refund_confirmed": {"count": 2, "amount_cents": 990},
        "pending_overdue": {"count": 1},
    }
    assert preview["activity_totals"] == expected
    assert {row["out_trade_no"] for row in preview["anomalies"]} == {"stale", "legacy"}
    assert (
        json.loads(checkpoint.read_text(encoding="utf-8"))["last_run"]["period_end"]
        == first["period_end"]
    )

    # Independent scheduler invocations share the durable cursor.
    with ThreadPoolExecutor(max_workers=2) as workers:
        runs = list(workers.map(lambda _: scheduler.run_reconciliation_full_cycle(), range(2)))
    assert sorted((run["activity_totals"] for run in runs), key=len) == [{}, expected]
    local = json.loads(checkpoint.read_text(encoding="utf-8"))["last_activity"]
    assert {(e["kind"], e["source_id"]) for e in local["events"]} == {
        ("payment_observed", "test-late"),
        ("refund_confirmed", "r1"),
        ("refund_confirmed", "r2"),
        ("pending_overdue", "stale"),
    }
    assert pay("late") == "already_paid"
    assert (
        order_store.confirm_refund_from_provider_query(
            out_trade_no="refund", out_request_no="r1", amount_cents=400
        )[0]
        == "already_confirmed"
    )
    Clock.instant += timedelta(hours=1)
    assert scheduler.run_reconciliation_full_cycle()["activity_totals"] == {}


def test_old_checkpoint_and_failed_write_do_not_rebook_older_evidence(tmp_path, monkeypatch):
    checkpoint = tmp_path / "state.json"
    ledger = tmp_path / "orders.json"
    monkeypatch.setattr(scheduler, "_state_path", lambda: checkpoint)
    monkeypatch.setenv("MODEL_PAYMENT_ORDER_STORE_PATH", str(ledger))
    old = datetime.now(UTC) - timedelta(hours=3)
    ledger.write_text(
        json.dumps(
            {
                "orders": {
                    "paid": _order("paid", "paid", old, trade_no="T1", paid_at=old.isoformat())
                }
            }
        )
    )
    original = json.dumps({"last_run": {"period_end": (old + timedelta(hours=1)).isoformat()}})
    checkpoint.write_text(original)
    with monkeypatch.context() as m:

        def fail(*args):
            raise OSError("injected checkpoint write failure")

        m.setattr(scheduler.os, "replace", fail)
        assert (
            scheduler.run_reconciliation_full_cycle()["error"]
            == "reconciliation_state_write_failed"
        )
    assert checkpoint.read_text(encoding="utf-8") == original
    result = scheduler.run_reconciliation_full_cycle()
    assert result["activity_totals"] == {}
    assert result["legacy_activity_review"]["observed_counts"] == {"payment_observed": 1}
    assert (
        scheduler.run_reconciliation_full_cycle()["legacy_activity_review"]
        == result["legacy_activity_review"]
    )
    saved = checkpoint.read_bytes()
    ledger.write_text('{"orders":{"lost":null}}')
    assert scheduler.run_reconciliation_full_cycle()["error"] == "reconciliation_source_unreadable"
    assert checkpoint.read_bytes() == saved

    original_row = _order(
        "A", "paid", old, trade_no="one-provider-payment", paid_at=old.isoformat()
    )
    ledger.write_text(
        json.dumps({"orders": {"A": original_row, "B": dict(original_row, out_trade_no="B")}})
    )
    assert scheduler.run_reconciliation_full_cycle()["error"] == "reconciliation_source_unreadable"
    assert checkpoint.read_bytes() == saved


@pytest.mark.parametrize(
    "fault",
    ["missing", "directory", "missing_orders", "malformed", "permission", "modstore", "postgres"],
)
def test_unavailable_order_source_preserves_cursor_and_replays_window(tmp_path, monkeypatch, fault):
    import builtins

    checkpoint = tmp_path / "state.json"
    ledger = tmp_path / "orders.json"
    monkeypatch.setattr(scheduler, "_state_path", lambda: checkpoint)
    monkeypatch.setenv("MODEL_PAYMENT_ORDER_STORE_PATH", str(ledger))
    monkeypatch.setenv("MODEL_PAYMENT_BACKEND", "json")
    start = datetime(2026, 12, 1, 10, tzinfo=UTC)

    class Clock(datetime):
        instant = start

        @classmethod
        def now(cls, tz=None):
            return cls.instant.astimezone(tz)

    monkeypatch.setattr(scheduler, "datetime", Clock)
    ledger.write_text('{"orders":{}}', encoding="utf-8")
    first = scheduler.run_reconciliation_full_cycle()
    assert first["success"] is True
    original_checkpoint = checkpoint.read_bytes()
    paid = start + timedelta(minutes=30)
    row = _order("late", "paid", paid, trade_no="T1", paid_at=paid.isoformat())
    original_ledger = json.dumps({"orders": {"late": row}})
    ledger.write_text(original_ledger, encoding="utf-8")
    Clock.instant = start + timedelta(hours=1)
    expected = {"payment_observed": {"count": 1, "amount_cents": 990}}
    assert scheduler.run_reconciliation_preview_cycle()["activity_totals"] == expected

    with monkeypatch.context() as m:
        if fault == "missing":
            ledger.unlink()
        elif fault == "directory":
            ledger.unlink()
            ledger.mkdir()
        elif fault == "missing_orders":
            ledger.write_text("{}", encoding="utf-8")
        elif fault == "malformed":
            ledger.write_text("{", encoding="utf-8")
        elif fault == "permission":
            real_open = builtins.open

            def deny_order_source(path, *args, **kwargs):
                if path == ledger:
                    raise PermissionError("isolated order source denial")
                return real_open(path, *args, **kwargs)

            m.setattr(builtins, "open", deny_order_source)
        else:
            m.setenv("MODEL_PAYMENT_BACKEND", fault)

        for run in (
            scheduler.run_reconciliation_preview_cycle,
            scheduler.run_reconciliation_full_cycle,
        ):
            receipt = run()
            assert receipt["success"] is False
            assert receipt["error"] == "reconciliation_source_unreadable"
            assert checkpoint.read_bytes() == original_checkpoint

    if ledger.is_dir():
        ledger.rmdir()
    ledger.write_text(original_ledger, encoding="utf-8")
    Clock.instant = start + timedelta(hours=2)
    assert scheduler.run_reconciliation_preview_cycle()["activity_totals"] == expected
    assert checkpoint.read_bytes() == original_checkpoint
    recovered = scheduler.run_reconciliation_full_cycle()
    assert recovered["success"] is True
    assert recovered["period_start"] == first["period_end"]
    assert recovered["activity_totals"] == expected
    assert (
        json.loads(checkpoint.read_text(encoding="utf-8"))["last_activity"]["events"][0][
            "source_id"
        ]
        == "T1"
    )
    Clock.instant += timedelta(hours=1)
    assert scheduler.run_reconciliation_full_cycle()["activity_totals"] == {}


def test_first_cycle_requires_an_observed_ledger_even_if_empty(tmp_path, monkeypatch):
    checkpoint = tmp_path / "state.json"
    ledger = tmp_path / "orders.json"
    monkeypatch.setattr(scheduler, "_state_path", lambda: checkpoint)
    monkeypatch.setenv("MODEL_PAYMENT_ORDER_STORE_PATH", str(ledger))
    monkeypatch.setenv("MODEL_PAYMENT_BACKEND", "json")
    for run in (
        scheduler.run_reconciliation_preview_cycle,
        scheduler.run_reconciliation_full_cycle,
    ):
        receipt = run()
        assert receipt["success"] is False
        assert receipt["error"] == "reconciliation_source_unreadable"
        assert not checkpoint.exists()
    ledger.write_text('{"orders":{}}', encoding="utf-8")
    assert scheduler.run_reconciliation_full_cycle()["success"] is True
    assert checkpoint.is_file()


def _publish_reconciliation_event(kind, ready, release, observed_at):
    """Separate process: pause the real writer after timestamping, before replace."""
    from app.infrastructure.payment import order_store

    order_store._utc_iso = lambda: observed_at
    original = order_store._atomic_write

    def pause(path, payload):
        ready.set()
        if not release.wait(15):
            raise TimeoutError("test writer was not released")
        original(path, payload)

    order_store._atomic_write = pause
    if kind == "payment_observed":
        assert (
            order_store.apply_notify_paid(
                out_trade_no="late", trade_no="T-late", total_amount="9.90"
            )[0]
            == "marked_paid"
        )
    else:
        assert (
            order_store.confirm_refund_from_provider_query(
                out_trade_no="late", out_request_no="R-late", amount_cents=400
            )[0]
            == "refund_confirmed"
        )


@pytest.mark.parametrize("kind, amount", [("payment_observed", 990), ("refund_confirmed", 400)])
def test_strict_reconciliation_waits_for_unpublished_event(tmp_path, monkeypatch, kind, amount):
    import multiprocessing
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace

    from app.infrastructure.payment import order_store

    checkpoint = tmp_path / "state.json"
    monkeypatch.setattr(scheduler, "_state_path", lambda: checkpoint)
    monkeypatch.setenv("MODEL_PAYMENT_ORDER_STORE_PATH", str(tmp_path / "orders.json"))
    monkeypatch.setenv("MODEL_PAYMENT_BACKEND", "json")
    order_store.record_checkout_pending(
        out_trade_no="late", plan_id="", amount_cents=990, amount_yuan="9.90"
    )
    if kind == "refund_confirmed":
        assert (
            order_store.apply_notify_paid(
                out_trade_no="late", trade_no="T-late", total_amount="9.90"
            )[0]
            == "marked_paid"
        )
        assert (
            order_store.reserve_refund_attempt(
                out_trade_no="late", out_request_no="R-late", amount_cents=400
            )[0]
            == "refund_reserved"
        )
    # Make the writer strictly precede the cutoff; equal wall-clock ticks
    # belong to the next half-open interval and do not exercise this race.
    cutoff = datetime.now(UTC) + timedelta(seconds=1)
    monkeypatch.setattr(
        scheduler, "datetime", SimpleNamespace(now=lambda tz: cutoff.astimezone(tz))
    )
    assert scheduler.run_reconciliation_full_cycle()["success"]
    observed_at = cutoff + timedelta(seconds=1)
    cutoff += timedelta(seconds=2)

    ctx = multiprocessing.get_context("spawn")
    ready, release = ctx.Event(), ctx.Event()
    process = ctx.Process(
        target=_publish_reconciliation_event, args=(kind, ready, release, observed_at.isoformat())
    )
    attempted = threading.Event()
    real_lock = order_store.exclusive_file_lock

    def observe_lock(*args, **kwargs):
        attempted.set()
        return real_lock(*args, **kwargs)

    monkeypatch.setattr(order_store, "exclusive_file_lock", observe_lock)
    process.start()
    try:
        assert ready.wait(10)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(scheduler.run_reconciliation_full_cycle)
            try:
                assert attempted.wait(5), "strict reconciliation skipped the writer sidecar"
                assert not future.done()
            finally:
                release.set()
            first = future.result(timeout=10)
        assert first["success"]
        assert _parse_dt(first["period_start"]) < observed_at < _parse_dt(first["period_end"])
        assert first["activity_totals"] == {kind: {"count": 1, "amount_cents": amount}}
        process.join(10)
        assert process.exitcode == 0
        cutoff += timedelta(seconds=1)
        assert scheduler.run_reconciliation_full_cycle()["activity_totals"] == {}
    finally:
        release.set()
        process.join(10)
        if process.is_alive():
            process.terminate()
            process.join(5)


def test_strict_order_lock_timeout_does_not_advance_cursor(tmp_path, monkeypatch):
    from app.infrastructure.payment import order_store

    checkpoint = tmp_path / "state.json"
    ledger = tmp_path / "orders.json"
    monkeypatch.setattr(scheduler, "_state_path", lambda: checkpoint)
    monkeypatch.setenv("MODEL_PAYMENT_ORDER_STORE_PATH", str(ledger))
    monkeypatch.setenv("MODEL_PAYMENT_BACKEND", "json")
    ledger.write_text('{"orders":{}}', encoding="utf-8")
    assert scheduler.run_reconciliation_full_cycle()["success"]
    original = checkpoint.read_bytes()

    def timeout(*args, **kwargs):
        raise TimeoutError("isolated ledger lock contention")

    monkeypatch.setattr(order_store, "exclusive_file_lock", timeout)
    # Ordinary non-strict reads retain their previous behavior.
    assert order_store.list_orders() == []
    for run in (
        scheduler.run_reconciliation_preview_cycle,
        scheduler.run_reconciliation_full_cycle,
    ):
        result = run()
        assert result["success"] is False
        assert result["error"] == "reconciliation_source_unreadable"
        assert checkpoint.read_bytes() == original
