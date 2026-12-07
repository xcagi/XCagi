"""Verify committed customer state across process termination and overlapping operations."""

import importlib.util
import json
import multiprocessing
import os
from functools import partial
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
            assert not status["closed"] and status["reconciled"]
            assert status["reconciliation"] == doc["reconciliation"]
            assert doc["reconciliation"]["order_ref"] == "ORDER-702"
            assert doc["timeline"] == []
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


def _registered_client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    mod = "xcagi-customer-service-bridge"
    entry = (
        Path(__file__).resolve().parents[2] / "mods" / "bridge" / mod / "backend" / "blueprints.py"
    )
    spec = importlib.util.spec_from_file_location("customer_progress_routes", entry)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    app = FastAPI()
    module.register_fastapi_routes(app, mod)
    return TestClient(app)


def _paused_public_update(data_dir, observed, resume, *, method):
    os.environ["XCAGI_DATA_DIR"] = data_dir
    read = pipelines._read_pipeline_file

    def pause(*args, **kwargs):
        record = read(*args, **kwargs)
        if not observed.is_set():
            observed.set()
            if not resume.wait(20):
                raise RuntimeError("other process did not release HTTP update")
        return record

    pipelines._read_pipeline_file = pause
    route = "/api/mod/xcagi-customer-service-bridge/user-cs/pipeline"
    if method == "POST":
        route += "/stage"
    with _registered_client() as client:
        response = client.request(method, route, json={"market_user_id": 702, "intake_sent": True})
    assert response.status_code == 200 and response.json()["success"]


@pytest.mark.parametrize(
    "other_operation,field",
    [
        (_paused_repair, "crm_db_synced_at"),
        (_paused_intake, "intake_sent"),
        pytest.param(partial(_paused_public_update, method="PUT"), "intake_sent", id="public-put"),
        pytest.param(
            partial(_paused_public_update, method="POST"), "intake_sent", id="public-stage"
        ),
    ],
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
        if other_operation is _paused_intake:
            assert any(entry["source"] == "demand_intake" for entry in doc["timeline"])
        assert not pipelines.build_closed_loop_status(702)["closed"]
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
    assert not pipelines.build_closed_loop_status(702)["closed"]


def test_public_stage_and_intake_are_a_single_commit_and_invalid_input_preserves_it(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    initial = pipelines.load_pipeline(707)
    path = pipelines._pipeline_file(707)
    actual_replace = os.replace
    published = []

    def inspect_replace(source, destination):
        if Path(destination) == path:
            published.append(json.loads(Path(source).read_bytes()))
        return actual_replace(source, destination)

    monkeypatch.setattr(os, "replace", inspect_replace)
    url = "/api/mod/xcagi-customer-service-bridge/user-cs/pipeline"
    with _registered_client() as client:
        idle = client.put(url, json={"market_user_id": 707}).json()
        assert idle["data"]["pipeline"] == initial and not published
        accepted = client.put(
            url, json={"market_user_id": 707, "stage": "quoted", "intake_sent": True}
        )
        assert accepted.json()["success"] and len(published) == 1
        assert published[0]["intake_sent"] and published[0]["stage"] == "quoted"
        assert [event["stage"] for event in published[0]["timeline"]] == ["quoted"]
        before = path.read_bytes()
        refused = client.post(
            url + "/stage", json={"market_user_id": 707, "stage": "invalid", "intake_sent": True}
        )
        assert not refused.json()["success"] and before == path.read_bytes() and len(published) == 1


@pytest.mark.parametrize("paid_first", [True, False])
def test_registered_signoff_and_payment_commute(tmp_path, monkeypatch, paid_first):
    from app.domain.shared_services.order_event_bridge import _record_reconciliation_if_user

    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    root = "/api/mod/xcagi-customer-service-bridge/user-cs"
    uid = 702
    body = {"market_user_id": uid}
    paid = {"user_id": uid, "out_trade_no": "SO-702", "total_amount": "3.25"}
    with _registered_client() as client:
        fields = {**body, "values": {"expected_out_trade_no": "SO-702"}}
        assert client.put(f"{root}/contract/fields", json=fields).json()["success"]
        if paid_first:
            assert _record_reconciliation_if_user(paid)
            before = pipelines.build_closed_loop_status(uid)
            assert before["reconciled"] and not before["delivered"] and not before["closed"]
        requested = client.post(f"{root}/delivery/signoff/request", json=body).json()["data"]
        sid = requested["signoff_id"]
        endpoint = f"{root}/delivery/signoff/confirm"
        assert not client.post(endpoint, json={"market_user_id": 703, "signoff_id": sid}).json()["success"]
        confirmed = client.post(endpoint, json={**body, "signoff_id": sid}).json()["data"]
        if not paid_first:
            before = pipelines.build_closed_loop_status(uid)
            assert before["delivered"] and not before["reconciled"] and not before["closed"]
            assert _record_reconciliation_if_user(paid)
        first = pipelines.build_closed_loop_status(uid)
        assert first["stage"] == "reconciled" and first["closed"]
        assert first["reconciliation"]["order_ref"] == first["signoff"]["order_ref"] == "SO-702"
        assert first["signoff"]["confirmed_at"] == confirmed["confirmed_at"]
        replay = client.post(endpoint, json={**body, "signoff_id": sid}).json()["data"]
        assert replay["confirmed_at"] == confirmed["confirmed_at"]
        assert pipelines.build_closed_loop_status(uid) == first
        assert _record_reconciliation_if_user({**paid, "out_trade_no": "OTHER"})
        assert not pipelines.build_closed_loop_status(uid)["closed"]


def test_retry_recovers_confirmed_receipt_after_pipeline_write_failure(tmp_path, monkeypatch):
    from app.domain.shared_services import user_cs_delivery_signoff as signoffs

    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    doc = pipelines.load_pipeline(702)
    doc["contract_fields"] = {"expected_out_trade_no": "ORDER-702"}
    pipelines.save_pipeline(doc)
    _reconcile(str(tmp_path))
    sid = signoffs.create_signoff_request(702)["signoff_id"]
    with monkeypatch.context() as failure:
        def interrupt(*args):
            raise OSError("simulated pipeline publication failure")

        failure.setattr(pipelines, "_write_pipeline_file", interrupt)
        with pytest.raises(OSError, match="publication failure"):
            signoffs.confirm_signoff(sid, market_user_id=702)
    status = pipelines.build_closed_loop_status(702)
    assert status["closed"] and status["signoff"]["signoff_id"] == sid
    recovered = signoffs.confirm_signoff(sid, market_user_id=702)
    assert recovered["confirmed_at"] == status["signoff"]["confirmed_at"]
    assert pipelines.load_pipeline(702)["stage"] == "reconciled"


def test_unbound_legacy_receipt_cannot_close_new_order(tmp_path, monkeypatch):
    from app.domain.shared_services import user_cs_delivery_signoff as signoffs

    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    first = signoffs.create_signoff_request(702)
    assert signoffs.create_signoff_request(702) == first
    signoffs.confirm_signoff(first["signoff_id"], market_user_id=702)
    _reconcile(str(tmp_path))
    assert not pipelines.build_closed_loop_status(702)["closed"]
    doc = pipelines.load_pipeline(702)
    doc["contract_fields"] = {"expected_out_trade_no": "ORDER-702"}
    pipelines.save_pipeline(doc)
    assert not pipelines.build_closed_loop_status(702)["closed"]
