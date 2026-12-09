"""Warehouse operation transitions against real, isolated SQLite files."""

import importlib.util
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "wms_test_tasks", ROOT / "mods/system/xcagi-wms/backend/tasks.py"
)
tasks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tasks)

PICK = {
    "id": 302,
    "kind": "pick",
    "quantity": "11.0020",
    "product_id": 4,
    "warehouse_id": 2,
    "location_id": 8,
    "batch_no": "C245",
    "unit": "kg",
}
DISPATCHER = (1, "王库管")
OPERATOR = (2, "陈师傅")
REVIEWER = (3, "张主管")


def create(path, *, source=None, wave="早班", assignee="陈师傅", request_id=None):
    with tasks.database(path, write=True) as db:
        return tasks.create(
            db,
            PICK if source is None else source,
            DISPATCHER,
            wave=wave,
            assignee=assignee,
            request_id=request_id or uuid4(),
        )


def act(path, version, action, *, actor=OPERATOR, **params):
    with tasks.database(path, write=True) as db:
        return tasks.transition(
            db, 1, {"expected_version": version, "action": action, **params}, actor
        )


def test_restart_exactly_once_and_handover(tmp_path):
    path = tmp_path / "work.sqlite3"
    key = uuid4()
    task = create(path, request_id=key)
    assert task["source"] == PICK and task["expected_quantity"] == "11.002"
    assert task["completed_quantity"] is None and task["can_cancel"]
    with tasks.database(path) as db:
        assert tasks.find_request(db, key, 302, "早班", "陈师傅", DISPATCHER) == task
        assert tasks.find_request(db, uuid4(), 302, "早班", "陈师傅", DISPATCHER) is None

    reported = act(path, 1, "report", completed_quantity="11.002")
    assert reported["status"] == "reported" and not reported["can_cancel"]
    assert reported["shortage_quantity"] == "0"
    closed = act(path, 2, "close", handover_ref="签收 106", actor=REVIEWER)
    assert closed["status"] == "closed" and closed["version"] == 3
    assert [event["actor_id"] for event in closed["history"]] == [1, 2, 3]
    assert closed["history"][-1]["params"] == {"handover_ref": "签收 106"}
    # These acknowledgements arrive late, including after restart and terminal state.
    assert act(path, 1, "report", completed_quantity="11.0020") == closed
    assert act(path, 2, "close", handover_ref="签收 106", actor=REVIEWER) == closed
    assert create(path, request_id=key) == closed
    assert create(path) == closed
    with pytest.raises(HTTPException) as wrong_actor:
        act(path, 1, "report", completed_quantity="11.002", actor=REVIEWER)
    assert wrong_actor.value.status_code == 409


def test_shortage_needs_explicit_disposition_and_keeps_physical_history(tmp_path):
    path = tmp_path / "work.sqlite3"
    create(path, source={**PICK, "kind": "putaway"})
    with pytest.raises(HTTPException) as missing_reason:
        act(path, 1, "report", completed_quantity="0.0019")
    assert missing_reason.value.status_code == 422
    shortage = act(path, 1, "report", completed_quantity="0.0019", reason="外箱破损")
    assert shortage["status"] == "exception" and shortage["shortage_quantity"] == "11.0001"
    with pytest.raises(HTTPException) as unreviewed:
        act(path, 2, "close", handover_ref="QC-5")
    assert unreviewed.value.status_code == 409
    rework = act(path, 2, "rework", reason="复点已隔离货物", actor=REVIEWER)
    assert rework["status"] == "assigned" and not rework["can_cancel"]
    assert rework["completed_quantity"] is None
    with pytest.raises(HTTPException) as unsafe_cancel:
        act(path, 3, "cancel", reason="取消")
    assert unsafe_cancel.value.status_code == 409
    corrected = act(path, 3, "report", completed_quantity="11", reason="复点后仍短少")
    assert corrected["shortage_quantity"] == "0.002"
    with pytest.raises(HTTPException) as incomplete_review:
        act(path, 4, "accept_shortage", reason="核对短少", actor=REVIEWER)
    assert incomplete_review.value.status_code == 422
    closed = act(path, 4, "accept_shortage", reason="差异确认", handover_ref="QC-5", actor=REVIEWER)
    assert closed["status"] == "closed" and closed["completed_quantity"] == "11"
    assert closed["history"][1]["params"] == {"completed_quantity": "0.0019", "reason": "外箱破损"}


def test_cancel_reissue_preserves_source_and_request_identity(tmp_path):
    path = tmp_path / "work.sqlite3"
    key = uuid4()
    create(path, request_id=key)
    cancelled = act(path, 1, "cancel", reason="换班", actor=DISPATCHER)
    assert cancelled["status"] == "cancelled"
    with pytest.raises(HTTPException) as late:
        act(path, 1, "report", completed_quantity="11.002")
    assert late.value.status_code == 409
    with pytest.raises(HTTPException):
        create(path, wave="晚班")
    reissued = act(
        path, 2, "reissue", wave="晚班", assignee="李师傅", reason="换班交接", actor=DISPATCHER
    )
    assert (reissued["id"], reissued["wave"], reissued["assignee"], reissued["can_cancel"]) == (
        1,
        "晚班",
        "李师傅",
        True,
    )
    assert create(path, request_id=key) == reissued
    assert create(path, source={**PICK, "product_name": "新名称"})["source"] == PICK
    with pytest.raises(HTTPException) as collision:
        create(path, source={**PICK, "id": 400}, request_id=key)
    assert collision.value.status_code == 409
    with tasks.database(path) as db:
        assert tasks.task_ids_for_sources(db, [302, 400]) == {302: 1}
        assert tasks.list_page(db, "assigned", 1, 10, wave="早班")["total"] == 0
        page = tasks.list_page(db, "assigned", 1, 10, wave="晚班")
        assert page["total"] == 1 and "history" not in page["data"][0]
        assert tasks.list_page(db, None, 2, 1)["data"] == []


@pytest.mark.parametrize("quantity", [True, "NaN", "Infinity", "-0.1", "0.00001", "12", "1e2"])
def test_invalid_report_does_not_advance(tmp_path, quantity):
    path = tmp_path / "work.sqlite3"
    create(path)
    with pytest.raises(HTTPException) as rejected:
        act(path, 1, "report", completed_quantity=quantity, reason="实点")
    assert rejected.value.status_code == 422
    with tasks.database(path) as db:
        assert len(tasks.receipt(db, 1)["history"]) == 1


def test_simultaneous_creates_and_conflicting_reports(tmp_path):
    path = tmp_path / "work.sqlite3"
    barrier = Barrier(2)
    key = uuid4()

    def start():
        barrier.wait(timeout=5)
        return create(path, request_id=key)

    def report(qty):
        barrier.wait(timeout=5)
        try:
            return act(path, 1, "report", completed_quantity=qty, reason="盘点回报")["version"]
        except HTTPException as exc:
            return exc.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.submit(start), pool.submit(start)
        assert first.result() == second.result()
        jobs = [pool.submit(report, qty) for qty in ("0", "1")]
        assert sorted(job.result() for job in jobs) == [2, 409]

    with tasks.database(path) as db:
        work = tasks.receipt(db, 1)
        assert work["status"] == "exception"
        assert len(work["history"]) == 2 and tasks.list_page(db, None, 1, 10)["total"] == 1


def test_failed_history_insert_rolls_back_transition(tmp_path, monkeypatch):
    path = tmp_path / "work.sqlite3"
    task = create(path)

    def fail(*args):
        raise RuntimeError("simulated write failure")

    monkeypatch.setattr(tasks, "_event", fail)
    with pytest.raises(RuntimeError, match="simulated write failure"):
        act(path, 1, "report", completed_quantity="11.002")
    with tasks.database(path) as db:
        assert tasks.receipt(db, 1) == task
    with tasks.database(tmp_path / "other-tenant.sqlite3") as db:
        assert tasks.list_page(db, None, 1, 10)["total"] == 0
        with pytest.raises(HTTPException) as missing:
            tasks.receipt(db, 1)
        assert missing.value.status_code == 404
