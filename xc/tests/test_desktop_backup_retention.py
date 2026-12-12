from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from app.desktop_runtime.backup_retention import cleanup_local_backups
from app.desktop_runtime.backup_scheduler import _has_backup_today, _make_weekly_copy
from app.desktop_runtime.desktop_runtime_paths import ensure_desktop_dirs
from app.desktop_runtime.migrate import backup_database


def _backup(backups_dir: Path, name: str, age_days: int = 0) -> Path:
    path = backups_dir / name
    _database(path)
    timestamp = (datetime.now() - timedelta(days=age_days)).timestamp()
    os.utime(path, (timestamp, timestamp))
    return path


def _database(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE proof (id INTEGER PRIMARY KEY)")
        connection.execute("INSERT INTO proof DEFAULT VALUES")


@pytest.mark.parametrize("version", ["unknown", "startup", "1.0.0.4"])
def test_backup_records_packaged_version_and_preserves_explicit_old_version(
    tmp_path, monkeypatch, version
):
    dirs = ensure_desktop_dirs(tmp_path)
    _database(dirs["data"] / "xcagi.db")
    resources = tmp_path / "resources"
    resources.mkdir()
    (resources / "build-info.json").write_text(
        json.dumps(
            {
                "version": "1.0.0.5",
                "gitSha": "a" * 40,
                "builtAt": "2026-10-07T12:00:00Z",
            }
        )
    )
    monkeypatch.setenv("XCAGI_DESKTOP_RESOURCES", str(resources))
    monkeypatch.setenv("FHD_DEPLOY_ROOT", str(tmp_path))
    monkeypatch.delenv("XCMAX_PRODUCT_VERSION", raising=False)
    result = backup_database(tmp_path, version)
    expected = "1.0.0.4" if version == "1.0.0.4" else "1.0.0.5"
    assert result is not None and result.name.startswith(f"xcagi-{expected}-")
    with sqlite3.connect(result) as connection:
        assert connection.execute("SELECT count(*) FROM proof").fetchone()[0] == 1


def test_cleanup_caps_automatic_backups_and_preserves_manual_files(tmp_path: Path) -> None:
    backups = tmp_path / "backups"
    backups.mkdir()
    oldest = _backup(backups, "xcagi-1.0.0-20260701000000.db", age_days=10)
    _backup(backups, "xcagi-1.0.0-20260702000000.db", age_days=3)
    weekly = _backup(backups, "xcagi-1.0.0-weekly-20260703000000.db", age_days=2)
    newest = _backup(backups, "xcagi-1.0.1-20260704000000.db", age_days=1)
    sidecar = oldest.with_name(f"{oldest.name}-wal")
    sidecar.write_bytes(b"wal")
    manual = _backup(backups, "xcagi-before-1.0.2-20260704-120000.db", age_days=20)
    user_backup = backups / "user-created.bak"
    user_backup.write_bytes(b"manual")

    removed = cleanup_local_backups(backups, keep=2)

    assert {path.name for path in removed} == {
        "xcagi-1.0.0-20260701000000.db",
        "xcagi-1.0.0-20260702000000.db",
    }
    assert newest.exists()
    assert weekly.exists()
    assert manual.exists()
    assert user_backup.exists()
    assert not sidecar.exists()


def test_cleanup_preserves_pending_rollback_backup_in_addition_to_limit(
    tmp_path: Path,
) -> None:
    backups = tmp_path / "backups"
    backups.mkdir()
    rollback = _backup(backups, "xcagi-1.0.0-20260701000000.db", age_days=10)
    middle = _backup(backups, "xcagi-1.0.1-20260702000000.db", age_days=2)
    newest = _backup(backups, "xcagi-1.0.2-20260703000000.db", age_days=1)
    (tmp_path / "rollback-marker.json").write_text(
        json.dumps({"databaseBackupPath": str(rollback)}),
        encoding="utf-8",
    )

    cleanup_local_backups(backups, keep=1)

    assert rollback.exists()
    assert newest.exists()
    assert not middle.exists()


def test_backup_database_prunes_immediately_and_protects_new_backup(
    tmp_path: Path,
) -> None:
    dirs = ensure_desktop_dirs(tmp_path)
    _database(dirs["data"] / "xcagi.db")

    with patch("app.desktop_runtime.migrate.cleanup_local_backups") as cleanup:
        result = backup_database(tmp_path, version="1.0.0")

    assert result is not None
    assert result.exists()
    cleanup.assert_called_once_with(dirs["backups"], protected=(result,))


def test_same_second_backups_preserve_versions_and_retention(tmp_path, monkeypatch):
    dirs = ensure_desktop_dirs(tmp_path)
    live = dirs["data"] / "xcagi.db"
    _database(live)
    now = datetime.now(UTC).replace(tzinfo=None)
    monkeypatch.setenv("XCAGI_LOCAL_BACKUP_KEEP", "2")
    with patch("app.desktop_runtime.migrate.utc_now_naive", return_value=now):
        before = backup_database(tmp_path, version="1.0.0.7")
        assert before is not None
        receipt = {
            "databaseBackupPath": str(before),
            "expectedDatabaseSha256": hashlib.sha256(before.read_bytes()).hexdigest(),
        }
        (dirs["root"] / "rollback-marker.json").write_text(json.dumps(receipt))
        with sqlite3.connect(live) as db:
            db.execute("INSERT INTO proof DEFAULT VALUES")
        after = backup_database(tmp_path, version="1.0.0.7")
    assert before and after and before != after
    for path, expected in ((before, 1), (after, 2)):
        with sqlite3.connect(path) as db:
            assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            assert db.execute("SELECT count(*) FROM proof").fetchone() == (expected,)
    assert _has_backup_today(dirs["backups"])
    weekly = _make_weekly_copy(after)
    assert weekly and weekly.read_bytes() == after.read_bytes()
    cleanup_local_backups(dirs["backups"], keep=1)
    assert before.exists() and weekly.exists() and not after.exists()
    assert hashlib.sha256(before.read_bytes()).hexdigest() == receipt["expectedDatabaseSha256"]


@pytest.mark.parametrize(
    "marker_bytes",
    [b"null", b"[]", b"true", b'"bad"', b"{", b'{"databaseBackupPath": []}', b"\xff"],
)
def test_cleanup_preserves_recovery_points_when_rollback_marker_invalid(tmp_path, marker_bytes):
    backups = tmp_path / "backups"
    backups.mkdir()
    older = _backup(backups, "xcagi-1.0.0-20260701000000.db", age_days=10)
    newest = _backup(backups, "xcagi-1.0.1-20260702000000.db")
    marker = tmp_path / "rollback-marker.json"
    marker.write_bytes(marker_bytes)

    assert cleanup_local_backups(backups, keep=1) == []
    assert older.exists() and newest.exists()
    assert marker.read_bytes() == marker_bytes

    marker.unlink()
    assert cleanup_local_backups(backups, keep=1) == [older]
    assert newest.exists()


def test_backup_succeeds_without_pruning_when_rollback_marker_is_invalid(tmp_path):
    dirs = ensure_desktop_dirs(tmp_path)
    _database(dirs["data"] / "xcagi.db")
    older = _backup(dirs["backups"], "xcagi-1.0.0-20260701000000.db", age_days=10)
    (dirs["root"] / "rollback-marker.json").write_text("[]", encoding="utf-8")

    result = backup_database(tmp_path, version="1.0.1")

    assert result is not None and result.exists()
    assert older.exists()
    with sqlite3.connect(result) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert connection.execute("SELECT count(*) FROM proof").fetchone() == (1,)


def test_empty_snapshot_cannot_displace_recoverable_business_data(tmp_path, monkeypatch):
    from app.desktop_runtime.migrate import recover_if_corrupt

    monkeypatch.setenv("XCAGI_LOCAL_BACKUP_KEEP", "1")
    dirs = ensure_desktop_dirs(tmp_path)
    live = dirs["data"] / "xcagi.db"
    _database(live)
    original = backup_database(tmp_path, version="original")
    assert original is not None
    with sqlite3.connect(live) as db:
        db.execute("DROP TABLE proof")
    assert backup_database(tmp_path, version="empty") is None
    assert list(dirs["backups"].glob("xcagi-*.db")) == [original]
    live.write_bytes(b"corrupt database")
    assert recover_if_corrupt(tmp_path)["action"] == "restored"
    with sqlite3.connect(live) as db:
        assert db.execute("SELECT id FROM proof").fetchall() == [(1,)]


@pytest.mark.parametrize("unusable", ["damaged", "schema_empty"])
def test_recent_unusable_snapshot_cannot_take_the_only_retention_slot(tmp_path, unusable):
    backups = tmp_path / "backups"
    backups.mkdir()
    today = datetime.now(UTC).strftime("%Y%m%d")
    original = backups / f"xcagi-v1-{today}000001.db"
    _database(original)
    broken = backups / f"xcagi-v1-{today}000002.db"
    if unusable == "damaged":
        broken.write_bytes(b"not a database")
    else:
        with sqlite3.connect(broken) as db:
            db.execute("VACUUM")
    assert broken.stat().st_size > 0
    os.utime(original, (broken.stat().st_mtime - 10,) * 2)
    cleanup_local_backups(backups, keep=1)
    assert original.is_file()
    with sqlite3.connect(original) as db:
        assert db.execute("SELECT id FROM proof").fetchall() == [(1,)]
    assert not broken.exists()


def test_scheduler_ignores_allocated_snapshot_with_no_business_tables(tmp_path):
    backups = tmp_path / "backups"
    backups.mkdir()
    stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    with sqlite3.connect(backups / f"xcagi-v1-{stamp}.db") as db:
        db.execute("VACUUM")
    assert not _has_backup_today(backups)

@pytest.mark.parametrize("version", [0, 17])
def test_pre_migration_snapshot_preserves_empty_schema_and_last_business_backup(
    tmp_path, monkeypatch, version
):
    from unittest.mock import Mock

    from app.desktop_runtime import migrate

    monkeypatch.setenv("XCAGI_LOCAL_BACKUP_KEEP", "1")
    dirs = ensure_desktop_dirs(tmp_path)
    live = dirs["data"] / "xcagi.db"
    _database(live)
    good = backup_database(tmp_path, version="original")
    with sqlite3.connect(live) as db:
        db.execute("DROP TABLE proof")
        db.execute(f"PRAGMA user_version = {version}")
    upgrade = Mock()
    monkeypatch.setattr(migrate, "run_alembic_upgrade", upgrade)
    # Desktop startup sets DATABASE_URL and the runtime paths directly. Keep
    # the empty migration database local to this test, including on failure.
    with patch.dict(os.environ):
        assert migrate.ensure_startup_migration(tmp_path)["action"] == "upgraded"
        assert os.environ["DATABASE_URL"].endswith(live.as_posix())
    upgrade.assert_called_once_with(tmp_path)
    assert good is not None and good.is_file()
    before_migration, = set(dirs["backups"].glob("xcagi-*.db")) - {good}
    with sqlite3.connect(before_migration) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (version,)
        assert db.execute("SELECT name FROM sqlite_schema").fetchall() == []
