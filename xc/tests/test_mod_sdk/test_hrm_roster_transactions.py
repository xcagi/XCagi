"""Keep shared historical references intact, including for legacy writers without foreign keys."""

import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.mod_sdk import hrm_workspace
from app.mod_sdk.mods_bus import import_mod_backend_py


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    path = tmp_path / "attendance.db"
    monkeypatch.setattr(hrm_workspace, "resolve_mod_private_sqlite_path", lambda _: path)
    package = Path(__file__).resolve().parents[2] / "mods" / "system" / "xcagi-hrm"
    service = import_mod_backend_py(str(package), "xcagi-hrm", "personnel")
    actor = hrm_workspace.HrmActor("test-owner", 7, True)

    def apply(action, employee_id=None, **facts):
        with hrm_workspace.roster_session(write=True) as conn:
            body = {"request_id": str(uuid4()), "reason": "人事确认", "confirmed": True, **facts}
            return service.change(conn, actor, action, employee_id, body)

    employee = apply(
        "onboard", employee_name="测试员", employee_no="007", department="研发", position="工程师"
    )
    return path, employee, apply


def test_journal_failure_rolls_back_transfer_and_department(workspace):
    path, employee, apply = workspace
    with closing(sqlite3.connect(path)) as db:
        db.execute(
            "CREATE TRIGGER fail_journal BEFORE INSERT ON hrm_changes "
            "BEGIN SELECT RAISE(ABORT,'test'); END"
        )
    with pytest.raises(HTTPException) as error:
        apply(
            "transfer",
            employee["id"],
            department="交付",
            position="主管",
            revision=employee["revision"],
        )
    assert error.value.status_code == 409
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT department,position FROM attendance_employees").fetchall() == [
            ("研发", "工程师")
        ]
        assert db.execute("SELECT department FROM attendance_departments").fetchall() == [("研发",)]
        assert db.execute("SELECT action FROM hrm_changes").fetchall() == [("onboard",)]


def test_legacy_writes_preserve_historical_identity_and_daily_records(workspace):
    path, employee, apply = workspace
    identity = employee["id"]
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA foreign_keys=OFF")
        db.execute("CREATE TABLE daily_fact (person INTEGER REFERENCES attendance_employees(id))")
        db.execute("INSERT INTO daily_fact VALUES (?)", (identity,))
        with pytest.raises(sqlite3.IntegrityError, match="hrm_employee_has_history"):
            db.execute("DELETE FROM attendance_employees WHERE id=?", (identity,))
    apply("offboard", identity, revision=employee["revision"])
    with closing(sqlite3.connect(path)) as db:
        with pytest.raises(sqlite3.IntegrityError, match="hrm_employee_archived"):
            db.execute("UPDATE attendance_employees SET department='变更' WHERE id=?", (identity,))
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute(
            "SELECT e.id FROM daily_fact d JOIN attendance_employees e ON e.id=d.person"
        ).fetchall() == [(identity,)]
        assert db.execute("SELECT action FROM hrm_changes ORDER BY id").fetchall() == [
            ("onboard",),
            ("offboard",),
        ]
