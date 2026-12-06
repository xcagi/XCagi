"""Independent SQLite authority and read-only source regressions."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from app.utils.path_io.external_sqlite import connect_sqlite, sqlite_conn


def test_external_source_is_read_only_and_never_created(tmp_path):
    path = tmp_path / "source # space.sqlite3"
    with closing(connect_sqlite(str(path))) as db:
        db.execute("CREATE TABLE facts (value TEXT)")
        db.execute("INSERT INTO facts VALUES ('original')")
        db.commit()

    with sqlite_conn(str(path)) as db:
        assert db.execute("SELECT value FROM facts").fetchall() == [("original",)]
        with pytest.raises(sqlite3.OperationalError):
            db.execute("UPDATE facts SET value='changed'")
        with pytest.raises(sqlite3.OperationalError):
            db.execute("CREATE TABLE unauthorized (value TEXT)")

    with sqlite_conn(str(path)) as db:
        assert db.execute("SELECT value FROM facts").fetchall() == [("original",)]
    missing = tmp_path / "missing.sqlite3"
    with pytest.raises(sqlite3.OperationalError), sqlite_conn(str(missing)):
        pass
    assert not missing.exists()


def test_authoritative_fingerprint_failure_cannot_fork_sidecar(tmp_path, monkeypatch):
    from app.application import shipment_excel_elt_fingerprint_store as store

    path = tmp_path / "legacy.sqlite3"
    monkeypatch.setattr(store, "_legacy_db_path", lambda: path)
    monkeypatch.setenv("FHD_SHIPMENT_ELT_FINGERPRINT_BACKEND", "auto")
    monkeypatch.setattr(store, "_orm_record", lambda *a, **kw: False)
    with pytest.raises(OSError, match="authoritative"):
        store.record_fingerprint("tenant:1", "fp")
    assert not path.exists()

    def failed_lookup(*args):
        raise sqlite3.OperationalError("database unavailable")

    monkeypatch.setattr(store, "_orm_has", failed_lookup)
    with pytest.raises(sqlite3.OperationalError, match="unavailable"):
        store.has_fingerprint("tenant:1", "fp")
    assert not path.exists()


def test_legacy_fingerprint_is_tenant_scoped_and_not_created_on_miss(tmp_path, monkeypatch):
    from app.application import shipment_excel_elt_fingerprint_store as store

    path = tmp_path / "legacy.sqlite3"
    monkeypatch.setattr(store, "_legacy_db_path", lambda: path)
    monkeypatch.setenv("FHD_SHIPMENT_ELT_FINGERPRINT_BACKEND", "auto")
    monkeypatch.setattr(store, "_orm_has", lambda *args: False)
    monkeypatch.setattr(store, "_orm_delete", lambda *args: None)
    assert not store.has_fingerprint("tenant:1", "fp")
    store.delete_fingerprint("tenant:1", "fp")
    assert not path.exists()

    monkeypatch.setenv("FHD_SHIPMENT_ELT_FINGERPRINT_BACKEND", "legacy")
    store.record_fingerprint("tenant:1", "fp", shipment_id=3)
    monkeypatch.setenv("FHD_SHIPMENT_ELT_FINGERPRINT_BACKEND", "auto")
    assert store.has_fingerprint("tenant:1", "fp")
    assert not store.has_fingerprint("tenant:2", "fp")
    store.delete_fingerprint("tenant:2", "fp")
    assert store.has_fingerprint("tenant:1", "fp")
