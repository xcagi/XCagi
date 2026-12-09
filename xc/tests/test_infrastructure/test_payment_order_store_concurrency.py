"""Cross-process checkout regression using isolated synthetic orders."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.infrastructure.payment import order_store

_WORKER = r"""
import os
import sys
import time
from pathlib import Path
from app.infrastructure.payment import order_store

directory, role, order = sys.argv[1:]
root = Path(directory)
os.environ["MODEL_PAYMENT_ORDER_STORE_PATH"] = str(root / "orders.json")
original_load = order_store._load

def controlled_load(*args, **kwargs):
    result = original_load(*args, **kwargs)
    (root / f"{role}.loaded").touch()
    target = root / ("release" if role == "A" else "A.done")
    deadline = time.monotonic() + 20
    while not target.exists():
        if time.monotonic() >= deadline:
            raise TimeoutError("test synchronization")
        time.sleep(0.02)
    return result

order_store._load = controlled_load
(root / f"{role}.started").touch()
try:
    order_store.record_checkout_pending(
        out_trade_no=order, plan_id="test-plan", amount_cents=700, amount_yuan="7.00"
    )
except ValueError as error:
    (root / f"{role}.result").write_text(str(error), encoding="utf-8")
else:
    (root / f"{role}.result").write_text("ok", encoding="utf-8")
finally:
    (root / f"{role}.done").touch()
"""


def _wait_for(path: Path, timeout: float = 15) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return True
        time.sleep(0.02)
    return path.exists()


def _worker(root: Path, role: str, order: str) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-c", _WORKER, str(root), role, order],
        cwd=Path(__file__).resolve().parents[2],
    )


def _stop(process: subprocess.Popen | None) -> None:
    if process is not None and process.poll() is None:
        process.kill()
        process.wait(timeout=15)


@pytest.mark.parametrize("same_order", [False, True])
def test_checkout_writers_serialize_read_modify_write(tmp_path, same_order):
    a = _worker(tmp_path, "A", "first")
    b = None
    try:
        assert _wait_for(tmp_path / "A.loaded")
        b = _worker(tmp_path, "B", "first" if same_order else "second")
        assert _wait_for(tmp_path / "B.started")
        stale_read = _wait_for(tmp_path / "B.loaded", timeout=1)
        (tmp_path / "release").touch()
        assert a.wait(timeout=20) == 0
        assert b.wait(timeout=20) == 0
        state = json.loads((tmp_path / "orders.json").read_text(encoding="utf-8"))
        assert (tmp_path / "A.result").read_text(encoding="utf-8") == "ok"
        if same_order:
            assert (tmp_path / "B.result").read_text(
                encoding="utf-8"
            ) == "payment_order_requires_manual_identity_reconciliation"
            assert set(state["orders"]) == {"first"}
        else:
            assert (tmp_path / "B.result").read_text(encoding="utf-8") == "ok"
            assert set(state["orders"]) == {"first", "second"}
        assert not stale_read
    finally:
        _stop(a)
        _stop(b)


def test_checkout_lock_released_when_writer_dies(tmp_path, monkeypatch):
    a = _worker(tmp_path, "A", "first")
    try:
        assert _wait_for(tmp_path / "A.loaded")
        a.kill()
        a.wait(timeout=15)
        monkeypatch.setenv("MODEL_PAYMENT_ORDER_STORE_PATH", str(tmp_path / "orders.json"))
        order_store.record_checkout_pending(
            out_trade_no="second", plan_id="test-plan", amount_cents=700, amount_yuan="7.00"
        )
        assert {row["out_trade_no"] for row in order_store.list_orders()} == {"second"}
    finally:
        _stop(a)


def test_corrupt_ledger_preserved_after_lock_acquisition(tmp_path, monkeypatch):
    path = tmp_path / "orders.json"
    path.write_bytes(b"{invalid")
    monkeypatch.setenv("MODEL_PAYMENT_ORDER_STORE_PATH", str(path))
    with pytest.raises(ValueError):
        order_store.record_checkout_pending(
            out_trade_no="first", plan_id="test-plan", amount_cents=700, amount_yuan="7.00"
        )
    assert path.read_bytes() == b"{invalid"


@pytest.mark.parametrize(
    ("require_complete", "require_source"), [(True, True), (True, False), (False, True)]
)
def test_strict_list_orders_waits_for_in_flight_cross_process_write(
    tmp_path, monkeypatch, require_complete, require_source
):
    """Issue #2017: strict reconciliation read must wait for an in-flight cross-process write."""
    import threading

    path = tmp_path / "orders.json"
    monkeypatch.setenv("MODEL_PAYMENT_ORDER_STORE_PATH", str(path))
    order_store.record_checkout_pending(
        out_trade_no="seed", plan_id="test-plan", amount_cents=100, amount_yuan="1.00"
    )
    a = _worker(tmp_path, "A", "in-flight")
    observed: list[list[dict]] = []
    reader_done = threading.Event()
    try:
        assert _wait_for(tmp_path / "A.loaded")

        def _strict_read() -> None:
            observed.append(
                order_store.list_orders(
                    require_complete=require_complete, require_source=require_source
                )
            )
            reader_done.set()

        reader = threading.Thread(target=_strict_read, daemon=True)
        reader.start()
        # Reader must block on the cross-process sidecar lock while writer A holds it.
        assert not reader_done.wait(timeout=0.3)
        (tmp_path / "release").touch()
        assert reader_done.wait(timeout=10)
        assert a.wait(timeout=15) == 0
        assert {row["out_trade_no"] for row in observed[0]} == {"seed", "in-flight"}
    finally:
        _stop(a)
