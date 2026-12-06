"""Verify committed customer state across process termination and overlapping operations."""

import json
import multiprocessing
import os
from pathlib import Path

import pytest

from app.domain.shared_services import user_cs_pipeline as pipelines


def _reconcile(data_dir, started=None, done=None):
    os.environ["XCAGI_DATA_DIR"] = data_dir
    if started is not None:
        started.set()
    pipelines.record_reconciliation(702, amount_yuan="3.25", order_ref="ORDER-702")
    if done is not None:
        done.set()


def _stop_during_publication(data_dir, when):
    replace = os.replace

    def stop(source, destination):
        if Path(destination).name == "702.json":
            if when == "before":
                os._exit(72)
            replace(source, destination)
            os._exit(73)
        return replace(source, destination)

    os.replace = stop
    _reconcile(data_dir)


@pytest.mark.parametrize("when,exit_code", [("before", 72), ("after", 73)])
def test_terminated_reconciliation_publishes_only_the_previous_or_complete_state(
    tmp_path, monkeypatch, when, exit_code
):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    initial = pipelines.load_pipeline(702)
    path = pipelines._pipeline_file(702)
    before = path.read_bytes()
    worker = multiprocessing.get_context("spawn").Process(
        target=_stop_during_publication, args=(str(tmp_path), when)
    )
    worker.start()
    try:
        worker.join(15)
        assert worker.exitcode == exit_code
        status = pipelines.build_closed_loop_status(702)
        if when == "before":
            assert path.read_bytes() == before and pipelines.load_pipeline(702) == initial
            assert not status["closed"]
        else:
            doc = json.loads(path.read_bytes())
            assert status["closed"] and status["reconciled"]
            assert status["reconciliation"] == doc["reconciliation"]
            assert doc["reconciliation"]["order_ref"] == "ORDER-702"
            assert [e["stage"] for e in doc["timeline"]] == ["delivered", "reconciled"]
    finally:
        if worker.is_alive():
            worker.terminate()
        worker.join(10)


def _paused_repair(data_dir, observed, resume):
    os.environ["XCAGI_DATA_DIR"] = data_dir
    clock = pipelines._now_iso

    def pause():
        if not observed.is_set():
            observed.set()
            if not resume.wait(20):
                raise RuntimeError("other process did not release test barrier")
        return clock()

    pipelines._now_iso = pause
    pipelines.repair_pipeline_crm(702)


def _paused_intake(data_dir, observed, resume):
    from app.application import user_cs_demand_intake_bridge as bridge
    from app.mod_sdk import host_services

    os.environ["XCAGI_DATA_DIR"] = data_dir
    clock = bridge.datetime

    class PausedClock:
        @staticmethod
        def now(tz):
            observed.set()
            if not resume.wait(20):
                raise RuntimeError("other process did not release intake barrier")
            return clock.now(tz)

    bridge.datetime = PausedClock
    host_services.mark_demand_intake_sent(702)


@pytest.mark.parametrize(
    "other_operation,field", [(_paused_repair, "crm_db_synced_at"), (_paused_intake, "intake_sent")]
)
def test_customer_operations_and_payment_commit_both_effects_across_processes(
    tmp_path, monkeypatch, other_operation, field
):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    pipelines.load_pipeline(702)
    ctx = multiprocessing.get_context("spawn")
    observed, resume, started, done = (ctx.Event() for _ in range(4))
    writer = ctx.Process(target=other_operation, args=(str(tmp_path), observed, resume))
    payment = ctx.Process(target=_reconcile, args=(str(tmp_path), started, done))
    writer.start()
    try:
        assert observed.wait(12)
        payment.start()
        assert started.wait(12)
        # A different customer's reconciliation remains available during the overlap.
        other = pipelines.record_reconciliation(703, amount_yuan="0.00", order_ref="ORDER-703")
        assert other["reconciliation"]["order_ref"] == "ORDER-703"
        done.wait(1)
        resume.set()
        writer.join(12)
        payment.join(12)
        assert writer.exitcode == payment.exitcode == 0
        doc = json.loads(pipelines._pipeline_file(702).read_bytes())
        assert doc[field] and doc["reconciliation"]["order_ref"] == "ORDER-702"
        if field == "intake_sent":
            assert any(entry["source"] == "demand_intake" for entry in doc["timeline"])
        assert pipelines.build_closed_loop_status(702)["closed"]
    finally:
        resume.set()
        for worker in (writer, payment):
            if worker.pid:
                if worker.is_alive():
                    worker.terminate()
                worker.join(10)


def test_failed_publication_does_not_leave_a_false_stage_or_timeline(tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    pipelines.load_pipeline(702)
    path = pipelines._pipeline_file(702)
    original = path.read_bytes()
    replace = os.replace

    def fail_for_receipt(source, target):
        if json.loads(Path(source).read_bytes()).get("reconciliation"):
            raise OSError("isolated publication failure")
        return replace(source, target)

    monkeypatch.setattr(os, "replace", fail_for_receipt)
    with pytest.raises(OSError, match="isolated publication"):
        _reconcile(str(tmp_path))
    assert path.read_bytes() == original
    assert not pipelines.build_closed_loop_status(702)["closed"]
    assert not list(path.parent.glob("*.tmp"))


def test_stage_without_receipt_stays_open_across_reload(tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    pipelines.set_pipeline_stage(702, "reconciled", note="manual")
    status = pipelines.build_closed_loop_status(702)
    assert status["stage"] == "reconciled" and not status["reconciled"] and not status["closed"]
    committed = pipelines.record_reconciliation(702, amount_yuan="0.00", order_ref="FREE-702")
    assert committed["reconciliation"]["order_ref"] == "FREE-702"
    assert pipelines.build_closed_loop_status(702)["closed"]
