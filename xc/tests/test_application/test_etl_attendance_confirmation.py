"""Whole-workbook attendance writes must never exceed the approved row scope."""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

from app.application.attendance_import_app_service import _ensure_schema
from app.application.elt.errors import EltError
from app.application.elt.preview_confirmation import record_confirmation
from app.application.elt.targets.batch import AttendanceAdapter
from app.db.models.elt import EltRun, EltRunRow
from tests.test_application.test_etl_preview_task_boundaries import (
    preview_store as preview_store,
)
from tests.test_application.test_etl_preview_task_boundaries import snapshot

EMPTY = "ELT_ATTENDANCE_EMPTY_SELECTION"


@pytest.fixture
def attendance_store(preview_store, tmp_path, monkeypatch):
    store = preview_store
    monkeypatch.setenv("FHD_ELT_LLM", "off")
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    store.workbook = tmp_path / "synthetic-attendance.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "明细"
    for row in (
        ["合成考勤"],
        [],
        ["部门", "性质", "姓名"],
        ["合成部门", "正班", "SYNTHETIC-KEEP"],
        ["合成部门", "正班", "SYNTHETIC-EXCLUDE"],
    ):
        sheet.append(row)
    workbook.save(store.workbook)
    workbook.close()
    store.attendance_db = tmp_path / "data" / "mod_dbs" / "taiyangniao_pro.db"
    store.attendance_db.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(store.attendance_db) as db:
        _ensure_schema(db)
    monkeypatch.setattr("app.utils.path_io.path_utils.get_app_data_dir", lambda: str(tmp_path))
    with store.factory() as db, store.workbook.open("rb") as stream:
        upload = store.service.save_upload(
            db,
            owner_user_id=7,
            file_name=store.workbook.name,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            stream=stream,
        )
        db.commit()
        store.run_id = store.service.create_preview(
            db, owner_user_id=7, upload_id=upload["upload_id"], target_type="attendance"
        )["id"]
    store.executor.futures[-1].result(timeout=10)
    reviewed = snapshot(store, store.run_id)
    from app.application.elt.service_support import load_json

    with store.factory() as db:
        store.attendance_target = load_json(db.get(EltRun, store.run_id).draft_json, {})[
            "attendance_target"
        ]
    assert reviewed["status"] == "preview_ready" and reviewed["summary"]["new"] == 2
    return store


def attendance_contents(store):
    with sqlite3.connect(store.attendance_db) as db:
        return tuple(db.iterdump())


def approve(store, revision, *, valid_rows_only=False):
    with store.factory() as db:
        return store.service.execute(
            db,
            run_id=store.run_id,
            owner_user_id=7,
            confirmed=True,
            valid_rows_only=valid_rows_only,
            preview_revision=revision,
        )


@pytest.mark.parametrize("boundary", ["approval", "worker"])
@pytest.mark.parametrize("selection", ["skip", "error", "none"])
def test_excluded_attendance_rows_never_reach_workbook_writer(
    attendance_store, boundary, selection
):
    store = attendance_store
    with store.factory() as db:
        rows = db.query(EltRunRow).filter_by(run_id=store.run_id).order_by(EltRunRow.id).all()
        patch = (
            {
                "validation_rules": [
                    {"field": "employee_name", "op": "enum", "value": ["SYNTHETIC-KEEP"]}
                ],
            }
            if selection == "error"
            else {
                "row_overrides": {
                    str(row.id): "skip" for row in (rows if selection == "none" else rows[1:])
                }
            }
        )
        store.service.update_draft(db, run_id=store.run_id, owner_user_id=7, patch=patch)
    if selection == "error":
        store.executor.futures[-1].result(timeout=10)
    reviewed = snapshot(store, store.run_id)
    assert reviewed["summary"]["error"] == (1 if selection == "error" else 0)
    only_valid = selection == "error"
    if boundary == "approval":
        approve(store, reviewed["preview_revision"], valid_rows_only=only_valid)
        store.executor.futures[-1].result(timeout=10)
    else:
        with store.factory() as db:
            run = db.get(EltRun, store.run_id)
            record_confirmation(run, reviewed["preview_revision"], valid_rows_only=only_valid)
            run.status = "executing"
            db.commit()
        store.service._execute_worker(store.run_id, 7, only_valid)
    current = snapshot(store, store.run_id)
    with sqlite3.connect(store.attendance_db) as db:
        names = {
            row[0]
            for row in db.execute("SELECT employee_name FROM attendance_employees").fetchall()
        }
    if selection == "none":
        assert current["summary"]["executed"] == 0 and names == set()
    elif selection == "error":
        assert current["status"] == "partial" and names == {"SYNTHETIC-KEEP"}
    else:
        assert "SYNTHETIC-EXCLUDE" not in names
        assert names == {"SYNTHETIC-KEEP"}


def test_complete_attendance_approval_writes_real_workbook(attendance_store):
    store = attendance_store
    reviewed = snapshot(store, store.run_id)
    approve(store, reviewed["preview_revision"])
    store.executor.futures[-1].result(timeout=10)
    current = snapshot(store, store.run_id)
    assert current["status"] == "completed" and current["summary"]["executed"] == 2
    with sqlite3.connect(store.attendance_db) as db:
        assert db.execute(
            "SELECT employee_name FROM attendance_employees ORDER BY employee_name"
        ).fetchmany(3) == [
            ("SYNTHETIC-EXCLUDE",),
            ("SYNTHETIC-KEEP",),
        ]
        assert db.execute("SELECT COUNT(*) FROM attendance_import_batches").fetchone()[0] == 1


def test_attendance_adapter_writes_only_the_rows_it_is_given(attendance_store):
    store = attendance_store
    before = attendance_contents(store)
    context = {
        "attendance_target": store.attendance_target,
        "owner_user_id": 7,
        "tenant_id": 1,
        "upload_path": str(store.workbook),
        "file_sha256": hashlib.sha256(store.workbook.read_bytes()).hexdigest(),
        "run_id": "scope-check",
        "row_count": 0,
        "total_rows": 2,
    }
    with pytest.raises(EltError) as error:
        AttendanceAdapter().execute_batch((), context)
    assert error.value.code == EMPTY
    assert attendance_contents(store) == before
    context["row_count"] = 1
    AttendanceAdapter().execute_batch(
        ({"employee_name": "SYNTHETIC-KEEP", "business_id": "keep-only"},),
        context,
    )
    with sqlite3.connect(store.attendance_db) as db:
        assert db.execute("SELECT employee_name FROM attendance_employees").fetchall() == [
            ("SYNTHETIC-KEEP",)
        ]
        assert db.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 0


def test_attendance_batch_all_skipped_still_returns_verified_workbook(attendance_store):
    store = attendance_store
    before = attendance_contents(store)
    source = store.workbook.read_bytes()
    result = AttendanceAdapter().execute_batch(
        (),
        {
            "attendance_target": store.attendance_target,
            "owner_user_id": 7,
            "tenant_id": 1,
            "upload_path": str(store.workbook),
            "file_sha256": hashlib.sha256(source).hexdigest(),
            "run_id": "all-skipped",
            "total_rows": 2,
            "skip_rows": 2,
        },
    )
    receipt = result["receipt"]
    assert result["executed"] == receipt["executed"] == 0
    assert receipt["idempotent_replay"] is True
    output = Path(receipt["output_path"])
    assert output.name == receipt["file_name"] == "elt-all-skipped.xlsx"
    assert hashlib.sha256(output.read_bytes()).hexdigest() == receipt["sha256"]
    workbook = load_workbook(output, read_only=True)
    try:
        rows = list(workbook.active.iter_rows(values_only=True))
        assert len(rows) == 1 and rows[0][0] == "员工姓名"
    finally:
        workbook.close()
    assert store.workbook.read_bytes() == source
    assert attendance_contents(store) == before


def test_attendance_replay_requires_the_originating_accounts_unchanged_receipt(
    preview_store, tmp_path, monkeypatch
):
    from app.application.elt.targets import batch

    store = preview_store
    monkeypatch.setenv("FHD_ELT_LLM", "off")
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(batch, "get_app_data_dir", lambda: str(tmp_path))
    monkeypatch.setattr("app.utils.path_io.path_utils.get_app_data_dir", lambda: str(tmp_path))
    path = tmp_path / "attendance.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "每日统计"
    sheet.append(["姓名", "工号", "日期", "上班时间"])
    sheet.append(["张一", "AT001", "2025-02-03", "09:00"])
    workbook.save(path)
    workbook.close()

    def preview(owner):
        with store.factory() as db, path.open("rb") as source:
            upload = store.service.save_upload(
                db, owner_user_id=owner, file_name=path.name, content_type=None, stream=source
            )
            db.commit()
            run_id = store.service.create_preview(
                db, owner_user_id=owner, upload_id=upload["upload_id"], target_type="attendance"
            )["id"]
        store.executor.futures[-1].result(timeout=10)
        return snapshot(store, run_id, owner)

    def confirm(owner, run):
        with store.factory() as db:
            store.service.execute(
                db,
                run_id=run["id"],
                owner_user_id=owner,
                confirmed=True,
                valid_rows_only=False,
                preview_revision=run["preview_revision"],
            )
        store.executor.futures[-1].result(timeout=10)
        return snapshot(store, run["id"], owner)

    first, competing = preview(7), preview(8)
    assert first["summary"]["new"] == competing["summary"]["new"] == 1
    assert confirm(7, first)["status"] == "completed"
    db_path = tmp_path / "data" / "mod_dbs" / "taiyangniao_pro.db"
    raced = confirm(8, competing)
    assert raced["status"] == "completed" and raced["summary"]["executed"] == 1
    with sqlite3.connect(db_path) as conn:
        assert conn.execute(
            "SELECT owner_user_id,COUNT(*) FROM attendance_daily_records GROUP BY owner_user_id ORDER BY owner_user_id"
        ).fetchall() == [("isolated-7", 1), ("isolated-8", 1)]

    # Each account may skip only its own independently committed target receipt.
    foreign = preview(8)
    assert foreign["summary"]["skip"] == 1 and foreign["summary"]["error"] == 0
    owned = preview(7)
    assert owned["summary"]["skip"] == 1 and owned["summary"]["error"] == 0
    replay = confirm(7, owned)
    assert replay["status"] == "completed" and replay["summary"]["executed"] == 0

    with store.factory() as db:
        origin = db.get(EltRun, first["id"])
        saved_receipt = origin.receipt_json
        origin.receipt_json = "{}"
        db.commit()
    # Losing the host projection does not discard the atomic target receipt.
    assert preview(7)["summary"]["skip"] == 1
    with store.factory() as db:
        db.get(EltRun, first["id"]).receipt_json = saved_receipt
        db.commit()

    stale = preview(7)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "UPDATE attendance_daily_records SET employee_name=? WHERE owner_user_id=?",
            ("复核", "isolated-7"),
        )
    with pytest.raises(EltError) as exc:
        confirm(7, stale)
    assert exc.value.code == "ELT_ATTENDANCE_REPLAY_UNVERIFIED"
    assert preview(7)["summary"]["error"] == 1


def _workbook_with_attendance_rows(path, sheets, *, styled_blank=False):
    workbook = Workbook()
    workbook.remove(workbook.active)
    for index, (kind, count) in enumerate(sheets):
        sheet = workbook.create_sheet(f"表{index}")
        if kind == "matrix":
            sheet.append(["2026年2月考勤表"])
            sheet.append(["姓名", *range(1, 29)])
            for name in ["张三", "李四"][:count]:
                sheet.append([name, "√"])
        else:
            sheet.append(["姓名", "日期"])
            for row in range(count):
                sheet.append([f"合成员工{row}", "2026-02-01"])
        if styled_blank:
            sheet.cell(sheet.max_row + 1, 1).number_format = "0.00"
    workbook.save(path)
    workbook.close()


@pytest.mark.parametrize(
    ("sheets", "styled_blank", "accepted"),
    [
        ([("normal", 1)], False, True),
        ([("normal", 2)], False, True),
        ([("normal", 2)], True, True),
        ([("normal", 1), ("normal", 1)], True, True),
        ([("normal", 2), ("normal", 2)], False, False),
        ([("normal", 3)], False, False),
        ([("matrix", 1), ("normal", 2)], False, False),
        ([("normal", 2), ("matrix", 1)], False, False),
    ],
)
def test_attendance_file_row_limit(tmp_path, sheets, styled_blank, accepted):
    from app.application.elt.parsers import parse_file

    path = tmp_path / "attendance.xlsx"
    _workbook_with_attendance_rows(path, sheets, styled_blank=styled_blank)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if accepted:
        dataset = parse_file(path, target_type="attendance", max_rows=2)
        try:
            assert len(dataset.rows) == sum(count for _, count in sheets)
            assert [row.row_number for row in dataset.rows] == [
                n for _, count in sheets for n in range(2, count + 2)
            ]
            assert all(row.provenance["slice"]["source_sha256"] == digest for row in dataset.rows)
        finally:
            dataset.close()
    else:
        with pytest.raises(EltError) as error:
            parse_file(path, target_type="attendance", max_rows=2)
        assert error.value.code == "ELT_ROW_LIMIT_EXCEEDED" and error.value.status_code == 413
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest


def test_attendance_file_row_limit_fails_preview_before_snapshot(
    preview_store, tmp_path, monkeypatch
):
    from functools import partial

    from app.application.elt import service_preview
    from app.application.elt.parsers import parse_file

    store = preview_store
    monkeypatch.setenv("FHD_ELT_LLM", "off")
    monkeypatch.setattr(service_preview, "parse_file", partial(parse_file, max_rows=2))
    path = tmp_path / "over-budget.xlsx"
    _workbook_with_attendance_rows(path, [("normal", 2), ("normal", 1)])
    attendance = tmp_path / "attendance.sqlite"
    with sqlite3.connect(attendance) as conn:
        _ensure_schema(conn)
        before = tuple(conn.iterdump())
    monkeypatch.setattr(AttendanceAdapter, "_db_path", staticmethod(lambda: attendance))
    with store.factory() as db, path.open("rb") as stream:
        upload = store.service.save_upload(
            db,
            owner_user_id=7,
            file_name=path.name,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            stream=stream,
        )
        db.commit()
        run_id = store.service.create_preview(
            db, owner_user_id=7, upload_id=upload["upload_id"], target_type="attendance"
        )["id"]
    store.executor.futures[-1].result(timeout=10)
    with store.factory() as db:
        run = db.get(EltRun, run_id)
        assert (run.status, run.error_code) == ("failed", "ELT_ROW_LIMIT_EXCEEDED")
        assert db.query(EltRunRow).filter_by(run_id=run_id).count() == 0
        assert run.executed_rows == 0
    with sqlite3.connect(attendance) as conn:
        assert tuple(conn.iterdump()) == before
