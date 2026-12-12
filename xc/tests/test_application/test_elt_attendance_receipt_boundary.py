"""Regression tests for attendance ELT receipt read error boundaries (#2202)."""

from __future__ import annotations

import json
import sqlite3

import pytest

from app.application.elt import attendance_target_store as store
from app.application.elt.errors import EltConflict


def _make_receipt_db(tmp_path, receipt_json: str, rolled_back: int = 0):
    db_path = tmp_path / "attendance.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE attendance_elt_receipts ("
        "run_id TEXT PRIMARY KEY, tenant_id INTEGER, owner_user_id INTEGER, "
        "request_sha256 TEXT, receipt_json TEXT, rolled_back INTEGER)"
    )
    conn.execute(
        "INSERT INTO attendance_elt_receipts VALUES (?, ?, ?, ?, ?, ?)",
        ("run-2202", 1, 7, "req-sha", receipt_json, rolled_back),
    )
    conn.commit()
    conn.close()
    return {
        "run_id": "run-2202",
        "file_sha256": "file-sha",
        "tenant_id": 1,
        "owner_user_id": 7,
        "attendance_target": {
            "tenant_id": 1,
            "owner_user_id": 7,
            "owner_key": "owner-7",
            "db_path": str(db_path),
        },
    }


@pytest.mark.parametrize("raw_json", ["{", "null", "[]", '"str"'])
def test_read_original_receipt_malformed_json_raises_elt_conflict(tmp_path, monkeypatch, raw_json):
    ctx = _make_receipt_db(tmp_path, raw_json, rolled_back=0)
    monkeypatch.setattr(store, "require_context_target", lambda c: c["attendance_target"])

    with pytest.raises(EltConflict) as raised:
        store.read_original_receipt(ctx)
    assert raised.value.code == "ELT_ATTENDANCE_RECEIPT_CHANGED"


@pytest.mark.parametrize("raw_json", ["{", "null", "[]"])
def test_read_rollback_receipt_malformed_json_raises_elt_conflict(tmp_path, monkeypatch, raw_json):
    ctx = _make_receipt_db(tmp_path, raw_json, rolled_back=1)
    monkeypatch.setattr(store, "require_context_target", lambda c: c["attendance_target"])

    with pytest.raises(EltConflict) as raised:
        store.read_rollback_receipt(ctx)
    assert raised.value.code == "ELT_ATTENDANCE_RECEIPT_CHANGED"


@pytest.mark.parametrize("rolling_back", [False, True], ids=["execute", "rollback"])
def test_read_receipt_deep_json_is_a_controlled_conflict(tmp_path, monkeypatch, rolling_back):
    raw = '{"nested":' + "[" * 10000 + "0" + "]" * 10000 + "}"
    ctx = _make_receipt_db(tmp_path, raw, rolled_back=int(rolling_back))
    monkeypatch.setattr(store, "require_context_target", lambda c: c["attendance_target"])
    reader = store.read_rollback_receipt if rolling_back else store.read_original_receipt

    with pytest.raises(EltConflict) as raised:
        reader(ctx)
    assert raised.value.code == "ELT_ATTENDANCE_RECEIPT_CHANGED"


def test_read_rollback_receipt_rejects_out_of_range_created_id(tmp_path, monkeypatch):
    receipt = {
        "target_binding": {
            "tenant_id": 1,
            "owner_user_id": 7,
            "owner_key": "owner-7",
            "db_path": str(tmp_path / "attendance.db"),
        },
        "run_id": "run-2202",
        "file_sha256": "file-sha",
        "request_sha256": "req-sha",
        "batch_id": 1,
        "row_receipts": [
            {
                "business_id": "row-1",
                "entities": [
                    {"table": "attendance_employees", "id": 2**63, "created": True}
                ],
            }
        ],
    }
    ctx = _make_receipt_db(tmp_path, json.dumps(receipt), rolled_back=1)
    with sqlite3.connect(ctx["attendance_target"]["db_path"]) as conn:
        conn.execute(
            "CREATE TABLE attendance_account_bindings ("
            "tenant_id INTEGER, account_id INTEGER, owner_key TEXT)"
        )
        conn.execute("INSERT INTO attendance_account_bindings VALUES (1, 7, 'owner-7')")
    monkeypatch.setattr(store, "require_context_target", lambda c: c["attendance_target"])

    with pytest.raises(EltConflict) as raised:
        store.read_rollback_receipt(ctx)
    assert raised.value.code == "ELT_ATTENDANCE_RECEIPT_CHANGED"


def test_read_original_receipt_sqlite_lock_raises_elt_conflict(tmp_path, monkeypatch):
    ctx = _make_receipt_db(tmp_path, "{}", rolled_back=0)
    monkeypatch.setattr(store, "require_context_target", lambda c: c["attendance_target"])

    def locked_connect(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(store.sqlite3, "connect", locked_connect)

    with pytest.raises(EltConflict) as raised:
        store.read_original_receipt(ctx)
    assert raised.value.code == "ELT_ATTENDANCE_RECEIPT_UNAVAILABLE"


@pytest.mark.parametrize("verified", [False, True])
@pytest.mark.parametrize(
    "raw",
    ["{", "null", "[]", '{"nested":' + "[" * 2000 + "0" + "]" * 2000 + "}"],
    ids=["syntax", "null", "array", "deep"],
)
def test_preview_rejects_unreadable_receipts_without_writing(tmp_path, raw, verified):
    ctx = _make_receipt_db(tmp_path, raw)
    path = tmp_path / "attendance.db"
    before = path.read_bytes()
    with pytest.raises(EltConflict) as raised:
        store.recorded_business_ids(ctx, verified=verified)
    assert raised.value.code == "ELT_ATTENDANCE_RECEIPT_CHANGED"
    assert path.read_bytes() == before


@pytest.mark.parametrize("verified", [False, True])
def test_preview_maps_unreadable_target_to_controlled_conflict(tmp_path, monkeypatch, verified):
    ctx = _make_receipt_db(tmp_path, "{}")

    def locked(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(store.sqlite3, "connect", locked)
    with pytest.raises(EltConflict) as raised:
        store.recorded_business_ids(ctx, verified=verified)
    assert raised.value.code == "ELT_ATTENDANCE_RECEIPT_UNAVAILABLE"


@pytest.mark.parametrize("verified", [False, True])
@pytest.mark.parametrize(
    "proofs", [None, [], [None], [{}], [{"business_id": " "}], [{"business_id": []}]]
)
def test_preview_rejects_unusable_business_ids(tmp_path, proofs, verified):
    raw = json.dumps({"batch_id": 1, "file_sha256": "file-sha", "row_receipts": proofs})
    ctx = _make_receipt_db(tmp_path, raw)
    with pytest.raises(EltConflict) as raised:
        store.recorded_business_ids(ctx, verified=verified)
    assert raised.value.code == "ELT_ATTENDANCE_RECEIPT_CHANGED"


@pytest.mark.parametrize("request_digest", ["req-sha", "other-sha", None])
def test_read_rollback_receipt_checks_original_request_digest(tmp_path, monkeypatch, request_digest):
    ctx = _make_receipt_db(tmp_path, "{}", rolled_back=1)
    receipt = {
        "target_binding": ctx["attendance_target"],
        "run_id": ctx["run_id"],
        "file_sha256": ctx["file_sha256"],
        "batch_id": 1,
        "executed": 1,
        "row_receipts": [
            {
                "business_id": "row-1",
                "entities": [{"table": "attendance_employees", "id": 2, "created": True}],
            }
        ],
    }
    if request_digest is not None:
        receipt["request_sha256"] = request_digest
    path = tmp_path / "attendance.db"
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE attendance_elt_receipts SET receipt_json=?", (json.dumps(receipt),))
        conn.execute(
            "CREATE TABLE attendance_account_bindings ("
            "tenant_id INTEGER, account_id INTEGER, owner_key TEXT)"
        )
        conn.execute("INSERT INTO attendance_account_bindings VALUES (1, 7, 'owner-7')")
        conn.execute("CREATE TABLE attendance_employees (id INTEGER)")
        conn.execute("CREATE TABLE attendance_import_batches (id INTEGER)")
    monkeypatch.setattr(store, "require_context_target", lambda c: c["attendance_target"])
    before = path.read_bytes()
    if request_digest == "req-sha":
        assert store.read_rollback_receipt(ctx) == receipt
    else:
        with pytest.raises(EltConflict) as raised:
            store.read_rollback_receipt(ctx)
        assert raised.value.code == "ELT_ATTENDANCE_RECEIPT_CHANGED"
    assert path.read_bytes() == before
