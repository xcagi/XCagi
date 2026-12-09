"""Manual restore must validate snapshots before replacing local database files."""

import sqlite3
from contextlib import closing

import pytest

from scripts import restore_sqlite_databases as restore


def _seed(path, value):
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE t(v)")
        conn.execute("INSERT INTO t VALUES (?)", (value,))
        conn.commit()


def _rows(path):
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute("SELECT v FROM t ORDER BY rowid").fetchall()


@pytest.fixture
def paths(tmp_path, monkeypatch):
    target = tmp_path / "target"
    target.mkdir()
    source = tmp_path / "source"
    source.mkdir()
    monkeypatch.setattr(restore, "get_db_path", lambda name: str(target / name))
    _seed(source / "products.db", 1)
    _seed(target / "products.db", 9)
    return source, target, tmp_path / "backup"


def test_source_wal_and_backup(paths):
    source, target, backup = paths
    with closing(sqlite3.connect(source / "products.db")) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute("INSERT INTO t VALUES (2)")
        conn.commit()
        restore.restore_from_file(source / "products.db", "products.db", backup)
        assert _rows(target / "products.db") == [(1,), (2,)]
        assert _rows(backup / "products.db") == [(9,)]


@pytest.mark.parametrize("empty", [False, True])
def test_invalid_source_preserves_target(paths, empty):
    source, target, backup = paths
    invalid = source / "invalid.db"
    if empty:
        sqlite3.connect(invalid).close()
    else:
        invalid.write_text("invalid")
    before = (target / "products.db").read_bytes()
    with pytest.raises((sqlite3.Error, ValueError)):
        restore.restore_from_file(invalid, "products.db", backup)
    assert (target / "products.db").read_bytes() == before


def test_directory_validates_all_sources_first(paths):
    source, target, backup = paths
    (source / "inventory.db").write_text("invalid")
    _seed(target / "inventory.db", 8)
    with pytest.raises((sqlite3.Error, ValueError)):
        restore.restore_from_directory(source, backup, include_units=False)
    assert _rows(target / "products.db") == [(9,)]
    assert _rows(target / "inventory.db") == [(8,)]


def test_live_target_wal_is_rejected(paths):
    source, target, backup = paths
    with closing(sqlite3.connect(target / "products.db")) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("INSERT INTO t VALUES (10)")
        conn.commit()
        with pytest.raises(ValueError):
            restore.restore_from_file(source / "products.db", "products.db", backup)
        assert _rows(target / "products.db") == [(9,), (10,)]


def test_existing_backup_not_overwritten(paths):
    source, target, backup = paths
    backup.mkdir()
    _seed(backup / "products.db", 77)
    with pytest.raises(FileExistsError):
        restore.restore_from_file(source / "products.db", "products.db", backup)
    assert _rows(target / "products.db") == [(9,)]
    assert _rows(backup / "products.db") == [(77,)]


@pytest.mark.parametrize("original", [b"", b"not a SQLite database"])
def test_invalid_target_is_preserved_before_restore(paths, original):
    source, target, backup = paths
    (target / "products.db").write_bytes(original)
    restore.restore_from_file(source / "products.db", "products.db", backup)
    assert _rows(target / "products.db") == [(1,)]
    assert (backup / "products.db").read_bytes() == original
