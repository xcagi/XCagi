"""The sync service delegates persistence without changing sidecar semantics."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

from app.db import xcmax_sync
from app.services import xcmax_sync_service as service


@pytest.fixture()
def db_path(monkeypatch, tmp_path):
    path = tmp_path / "sync.db"
    monkeypatch.setattr(xcmax_sync, "_db_path", path)
    return path


def test_meta_helpers_delegate_to_existing_dao(db_path):
    with (
        patch.object(xcmax_sync.SyncDb, "read_meta", return_value={"synthetic": True}) as read,
        patch.object(xcmax_sync.SyncDb, "write_meta") as write,
    ):
        assert service._read_sync_meta("key") == {"synthetic": True}
        service._write_sync_meta("key", {"value": 1})
    read.assert_called_once_with("key")
    write.assert_called_once_with("key", {"value": 1})


def test_meta_serialization_and_commit_survive_reopen(db_path):
    xcmax_sync.SyncDb.write_meta("key", {"name": "合成样例", "at": datetime(2026, 10, 22)})
    assert xcmax_sync.SyncDb.read_meta("key") == {"name": "合成样例", "at": "2026-10-22 00:00:00"}
    assert xcmax_sync.SyncDb.read_meta("absent") == {}


@pytest.mark.parametrize("operation", ["read", "write"])
def test_meta_does_not_rebuild_a_corrupt_existing_database(db_path, operation):
    original = b"synthetic invalid sqlite file"
    db_path.write_bytes(original)
    with pytest.raises(sqlite3.DatabaseError):
        if operation == "read":
            service._read_sync_meta("key")
        else:
            service._write_sync_meta("key", {"value": 1})
    assert db_path.read_bytes() == original
    assert list(db_path.parent.glob("*.incompatible-*")) == []


@pytest.mark.parametrize("operation", ["read", "write"])
def test_meta_connection_closes_when_schema_access_fails(db_path, operation):
    conn = MagicMock()
    with (
        patch.object(xcmax_sync.sqlite3, "connect", return_value=conn),
        patch.object(
            xcmax_sync, "_ensure_schema", side_effect=sqlite3.OperationalError("synthetic error")
        ),
        pytest.raises(sqlite3.OperationalError),
    ):
        if operation == "read":
            xcmax_sync.SyncDb.read_meta("key")
        else:
            xcmax_sync.SyncDb.write_meta("key", {})
    conn.close.assert_called_once_with()


def test_pending_inbox_keeps_limit_status_and_row_contract(db_path):
    db = xcmax_sync.SyncDb()
    db.enqueue_inbox(
        [{"entity_type": "synthetic", "entity_id": str(n), "payload": {"n": n}} for n in range(3)]
    )
    db.mark_inbox_applied(1)
    rows = db.get_pending_inbox(limit=1)
    assert len(rows) == 1
    assert rows[0]["id"] == 2
    assert set(rows[0]) == {
        "id",
        "entity_type",
        "entity_id",
        "operation",
        "payload_json",
        "origin_node",
    }
    assert db.get_pending_inbox(limit=0) == []
    assert len(db.get_pending_inbox()) == 2


def test_apply_inbox_delegates_pending_read(db_path):
    db = MagicMock()
    db.get_pending_inbox.return_value = []
    with patch.object(xcmax_sync, "SyncDb", return_value=db):
        assert service.apply_inbox(limit=7) == {"applied": 0, "conflicts": 0, "errors": 0}
    db.get_pending_inbox.assert_called_once_with(limit=7)


@pytest.mark.parametrize("payload", [None, False, [], "", 0])
def test_invalid_sync_payload_remains_available_for_review(db_path, payload):
    db = xcmax_sync.SyncDb()
    db.enqueue_inbox([{"entity_type": "personnel", "entity_id": "test", "payload": payload}])
    assert service.apply_inbox() == {"applied": 0, "conflicts": 1, "errors": 1}
    assert json.loads(db.get_conflict(1)["payload_json"]) == payload


def test_failed_domain_operation_preserves_original_sync_record(db_path):
    from sqlalchemy.exc import IntegrityError

    db = xcmax_sync.SyncDb()
    payload = {"market_user_id": 7, "projects": {"example": {"name": "Example"}}}
    db.enqueue_inbox(
        [{"entity_type": "private_mod_delivery", "entity_id": "7", "payload": payload}]
    )
    original = db.get_pending_inbox()[0]

    with patch(
        "app.application.private_mod_delivery_sync.apply_account_state",
        side_effect=IntegrityError("test statement", {}, ValueError("original reason")),
    ) as write:
        assert service.apply_inbox() == {"applied": 0, "conflicts": 1, "errors": 1}
    write.assert_called_once_with("market:7", payload)

    with closing(sqlite3.connect(db_path)) as conn:
        row = conn.execute(
            "SELECT entity_type, entity_id, operation, payload_json, status, conflict_note, "
            "applied_at FROM sync_inbox WHERE id = ?",
            (original["id"],),
        ).fetchone()
    assert row == (
        "private_mod_delivery",
        "7",
        "sync",
        original["payload_json"],
        "conflict",
        "IntegrityError",
        None,
    )
    assert service.apply_inbox() == {"applied": 0, "conflicts": 0, "errors": 0}


@pytest.mark.parametrize(
    "entity",
    [
        "attendance",
        "approval",
        "approval_flow",
        "print_job",
        "template",
        "model_config",
        "im_message",
        "im_read_state",
    ],
)
def test_legacy_sync_envelopes_require_authoritative_business_receipts(db_path, entity):
    db = xcmax_sync.SyncDb()
    assert entity not in service._ENTITY_APPLIERS
    original = {"id": 17}
    db.enqueue_inbox(
        [{"entity_type": entity, "entity_id": "17", "operation": "update", "payload": original}]
    )
    assert service.apply_inbox() == {"applied": 0, "conflicts": 1, "errors": 1}
    assert json.loads(db.get_conflict(1)["payload_json"]) == original
    assert service.apply_inbox() == {"applied": 0, "conflicts": 0, "errors": 0}


@pytest.mark.parametrize("entity", ["ecosystem", "workflow_employee"])
def test_projection_inbox_uses_existing_metadata_writer_on_replay(db_path, entity):
    db = xcmax_sync.SyncDb()
    payload = {"enabled": True, "employee_id": "test"}
    envelope = {"entity_type": entity, "entity_id": "test", "payload": payload}
    key = f"{entity}:test"
    with patch.object(
        xcmax_sync.SyncDb, "write_meta", wraps=xcmax_sync.SyncDb.write_meta
    ) as write:
        for _ in range(2):
            db.enqueue_inbox([envelope])
            assert service.apply_inbox() == {"applied": 1, "conflicts": 0, "errors": 0}
        assert write.call_count == 2
        write.assert_called_with(key, payload)
    with closing(sqlite3.connect(db_path)) as conn:
        rows = conn.execute("SELECT value FROM sync_meta WHERE key=?", (key,)).fetchall()
    assert [json.loads(row[0]) for row in rows] == [payload]


def test_workflow_projection_delete_uses_existing_dao_and_preserves_other_keys(db_path):
    db = xcmax_sync.SyncDb()
    key = "workflow_employee:test"
    other = "workflow_employee:other"
    db.write_meta(key, {"employee_id": "test"})
    db.write_meta(other, {"employee_id": "other"})
    envelope = {
        "entity_type": "workflow_employee",
        "entity_id": "test",
        "operation": "delete",
        "payload": {},
    }
    with patch.object(xcmax_sync.SyncDb, "delete_meta", wraps=db.delete_meta) as delete:
        for _ in range(2):
            db.enqueue_inbox([envelope])
            assert service.apply_inbox() == {"applied": 1, "conflicts": 0, "errors": 0}
        assert delete.call_count == 2
        delete.assert_called_with(key)
    with closing(sqlite3.connect(db_path)) as conn:
        rows = conn.execute("SELECT key, value FROM sync_meta").fetchall()
    assert [(k, json.loads(v)) for k, v in rows] == [(other, {"employee_id": "other"})]


@pytest.mark.parametrize(
    ("entity", "operation", "method"),
    [
        ("ecosystem", "sync", "write_meta"),
        ("workflow_employee", "sync", "write_meta"),
        ("workflow_employee", "delete", "delete_meta"),
    ],
)
def test_projection_writer_failure_keeps_original_inbox_and_previous_value(
    db_path, entity, operation, method
):
    db = xcmax_sync.SyncDb()
    key = f"{entity}:test"
    previous = {"enabled": False}
    payload = {"enabled": True}
    db.write_meta(key, previous)
    db.enqueue_inbox(
        [{"entity_type": entity, "entity_id": "test", "operation": operation, "payload": payload}]
    )
    with patch.object(
        xcmax_sync.SyncDb, method, side_effect=sqlite3.OperationalError("synthetic write failure")
    ) as write:
        assert service.apply_inbox() == {"applied": 0, "conflicts": 1, "errors": 1}
        write.assert_called_once()
    assert json.loads(db.get_conflict(1)["payload_json"]) == payload
    assert db.read_meta(key) == previous


def test_delete_meta_preserves_corrupt_existing_database(db_path):
    original = b"synthetic invalid sqlite file"
    db_path.write_bytes(original)
    with pytest.raises(sqlite3.DatabaseError):
        xcmax_sync.SyncDb.delete_meta("key")
    assert db_path.read_bytes() == original
    assert list(db_path.parent.glob("*.incompatible-*")) == []


def test_historical_inventory_identifies_candidates_without_mutation(db_path):
    from scripts.audit_historical_sync import inbox_inventory, inventory

    db = xcmax_sync.SyncDb()
    db.enqueue_inbox([
        {"entity_type": "personnel", "entity_id": "example", "operation": "delete"},
        {"entity_type": "department", "entity_id": "other"},
    ])
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            "CREATE TABLE products (id INTEGER PRIMARY KEY, source_file TEXT, "
            "model_number TEXT, name TEXT, unit TEXT, specification TEXT, price REAL, "
            "owner_user_id INTEGER)"
        )
        conn.executemany(
            "INSERT INTO products VALUES (?, ?, 'same', 'private-name', 'unit', '', 0, ?)",
            [(1, "xcmax_sync", 1), (2, "xcmax_sync", 1),
             (3, "xcmax_sync", 2), (4, "manual", 1)],
        )
        conn.commit()
    original = db_path.read_bytes()
    report = inventory(db_path)
    assert report["status"] == "inventory_only"
    assert report["tables"]["products"] == {
        "status": "review_required",
        "tagged_row_ids": [1, 2, 3],
        "tagged_rows": 3,
        "candidate_duplicate_groups": 1,
        "candidate_excess_rows": 1,
        "scope_columns": ["owner_user_id"],
    }
    assert report["tables"]["customers"] == {"status": "schema_unverified"}
    assert "private-name" not in json.dumps(report)
    assert inbox_inventory(db_path) == [
        {"entity_type": "department", "operation": "sync", "status": "pending", "count": 1},
        {"entity_type": "personnel", "operation": "delete", "status": "pending", "count": 1},
    ]
    assert db_path.read_bytes() == original


def test_historical_inventory_never_creates_or_rebuilds_files(db_path):
    from scripts.audit_historical_sync import inventory

    with pytest.raises(FileNotFoundError):
        inventory(db_path)
    assert not db_path.exists()
    original = b"invalid historical database"
    db_path.write_bytes(original)
    with pytest.raises(sqlite3.DatabaseError):
        inventory(db_path)
    assert db_path.read_bytes() == original
