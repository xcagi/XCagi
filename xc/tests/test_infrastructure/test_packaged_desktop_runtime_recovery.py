"""Regression coverage for failures discovered in the installed macOS app."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest


def test_clear_missing_local_mod_also_clears_runtime_integrity_issue() -> None:
    from app.infrastructure.mods import missing_local_state

    missing_local_state._MISSING_LOCAL.add("coating-industry")
    with patch("app.runtime_integrity.clear_runtime_issue") as clear_issue:
        missing_local_state.clear_mod_missing_locally("coating-industry")

    assert "coating-industry" not in missing_local_state._MISSING_LOCAL
    clear_issue.assert_called_once_with("industry_mod:coating-industry")


def test_missing_open_industry_mod_is_restored_from_bundled_seed_before_mount() -> None:
    from app.infrastructure.mods.mod_manager import ensure_mod_api_ready

    mm = MagicMock()
    mm._loaded_mods = set()
    mm._http_routes_registered = set()
    mm.resolve_mod_directory.return_value = None

    def seed_industry(mod_id: str) -> dict[str, object]:
        mm._loaded_mods.add(mod_id)
        return {"success": True, "status": "seeded", "mod_id": mod_id}

    with (
        patch("app.infrastructure.mods.mod_manager.is_mods_disabled", return_value=False),
        patch("app.infrastructure.mods.mod_manager._restore_entitlements_from_session_id"),
        patch("app.infrastructure.mods.mod_manager._mod_allowed_for_api_load", return_value=True),
        patch("app.infrastructure.mods.mod_manager.get_mod_manager", return_value=mm),
        patch(
            "app.mod_sdk.industry_seed.open_industry_seed_mod_ids",
            return_value=["coating-industry"],
        ),
        patch("app.mod_sdk.industry_seed.seed_industry_mod", side_effect=seed_industry) as seed,
        patch("app.infrastructure.mods.mod_manager.clear_mod_missing_locally") as clear_missing,
        patch("app.fastapi_app.get_fastapi_app", return_value="app"),
        patch(
            "app.infrastructure.mods.mod_manager._register_single_mod_http_routes",
            return_value=True,
        ) as register,
    ):
        assert ensure_mod_api_ready("coating-industry", session_id="session") is True

    seed.assert_called_once_with("coating-industry")
    mm.load_mod.assert_not_called()
    clear_missing.assert_called_with("coating-industry")
    register.assert_called_once_with("app", mm, "coating-industry")


def test_pick_recovery_revision_prefers_latest_known_revision_on_or_before_stamp_date() -> None:
    from app.desktop_runtime.migrate import _pick_recovery_revision

    known = {
        "2026_06_22_baseline_squashed_schema",
        "2026_08_10_erp_absorb_orthogonal",
        "2026_08_20_repair_products_uom",
        "2026_08_31_enterprise_cs_ai",
    }
    # 事故复现：2026_08_24_erp_hr_attendance 已从链中删除，恢复点应落在 08_20。
    assert (
        _pick_recovery_revision("2026_08_24_erp_hr_attendance", known)
        == "2026_08_20_repair_products_uom"
    )
    # 时间早于链中所有节点 → 回退到链上最早的日期节点。
    assert (
        _pick_recovery_revision("2026_01_01_something", known)
        == "2026_06_22_baseline_squashed_schema"
    )
    # 戳本身不带日期前缀 → 同样回退到最早节点。
    assert (
        _pick_recovery_revision("legacy_plain_stamp", known)
        == "2026_06_22_baseline_squashed_schema"
    )


def test_repair_unknown_stamped_revision_snapshots_and_restamps(tmp_path) -> None:
    import sqlite3

    from app.desktop_runtime import migrate

    data_dir = tmp_path / "xcagi-root"
    db_dir = data_dir / "data"
    db_dir.mkdir(parents=True)
    db = db_dir / "xcagi.db"
    with sqlite3.connect(str(db)) as conn:
        conn.execute("create table alembic_version (version_num varchar(32) not null)")
        conn.execute("insert into alembic_version values ('2026_08_24_erp_hr_attendance')")

    with (
        patch.object(
            migrate,
            "_known_alembic_revisions",
            return_value={"2026_08_20_repair_products_uom", "2026_08_31_enterprise_cs_ai"},
        ),
        patch.object(migrate, "_run_alembic_cli") as cli,
    ):
        result = migrate.repair_unknown_stamped_revision(data_dir)

    assert result == {
        "from": "2026_08_24_erp_hr_attendance",
        "to": "2026_08_20_repair_products_uom",
    }
    # 恢复点写入 alembic_version（直接覆写，不走 alembic CLI）。
    with sqlite3.connect(str(db)) as conn:
        assert (
            conn.execute("select version_num from alembic_version").fetchone()[0]
            == "2026_08_20_repair_products_uom"
        )
    # 修复路径不得再调用 alembic CLI（在线 stamp 会先解析链外旧戳并失败）。
    cli.assert_not_called()
    # 先留热备份快照再动版本表。
    backups = list((data_dir / "backups").glob("xcagi-pre-revfix-*.db"))
    assert len(backups) == 1


@pytest.mark.parametrize(
    "concurrent_stamps",
    [("current",), ("legacy", "current"), ("legacy", "legacy"), ()],
    ids=["replaced", "additional", "duplicate", "removed"],
)
def test_repair_preserves_stamp_set_changed_after_backup(tmp_path, monkeypatch, concurrent_stamps):
    import sqlite3

    from app.desktop_runtime import migrate

    root = tmp_path / "xcagi-root"
    db = root / "data" / "xcagi.db"
    db.parent.mkdir(parents=True)
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE alembic_version (version_num TEXT NOT NULL)")
        conn.execute("INSERT INTO alembic_version VALUES ('legacy')")
        conn.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO orders VALUES (42)")

    backup = migrate.backup_database

    def backup_then_commit(*args, **kwargs):
        snapshot = backup(*args, **kwargs)
        assert snapshot is not None
        with sqlite3.connect(db) as other:
            other.execute("DELETE FROM alembic_version")
            other.executemany(
                "INSERT INTO alembic_version VALUES (?)", [(stamp,) for stamp in concurrent_stamps]
            )
        return snapshot

    monkeypatch.setattr(migrate, "_known_alembic_revisions", lambda: {"2026_08_20_base", "current"})
    monkeypatch.setattr(migrate, "backup_database", backup_then_commit)
    with pytest.raises(RuntimeError, match="revision changed"):
        migrate.repair_unknown_stamped_revision(root)

    with sqlite3.connect(db) as conn:
        live = conn.execute("SELECT version_num FROM alembic_version").fetchall()
        assert tuple(row[0] for row in live) == concurrent_stamps
        assert conn.execute("SELECT id FROM orders").fetchall() == [(42,)]
    (snapshot,) = (root / "backups").glob("xcagi-pre-revfix-*.db")
    with sqlite3.connect(snapshot) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchall() == [("legacy",)]


def test_repair_skips_when_stamp_is_in_chain(tmp_path) -> None:
    import sqlite3

    from app.desktop_runtime import migrate

    data_dir = tmp_path / "xcagi-root"
    db_dir = data_dir / "data"
    db_dir.mkdir(parents=True)
    db = db_dir / "xcagi.db"
    with sqlite3.connect(str(db)) as conn:
        conn.execute("create table alembic_version (version_num varchar(32) not null)")
        conn.execute("insert into alembic_version values ('2026_08_31_enterprise_cs_ai')")

    with (
        patch.object(
            migrate,
            "_known_alembic_revisions",
            return_value={"2026_08_31_enterprise_cs_ai"},
        ),
        patch.object(migrate, "_run_alembic_cli") as cli,
        patch.object(migrate, "backup_database") as backup,
    ):
        assert migrate.repair_unknown_stamped_revision(data_dir) is None

    cli.assert_not_called()
    backup.assert_not_called()


def test_repair_keeps_stamp_from_newer_build_and_skips_upgrade(tmp_path) -> None:
    import sqlite3

    from app.desktop_runtime import migrate

    data_dir = tmp_path / "xcagi-root"
    db_dir = data_dir / "data"
    db_dir.mkdir(parents=True)
    db = db_dir / "xcagi.db"
    with sqlite3.connect(str(db)) as conn:
        conn.execute("create table alembic_version (version_num varchar(32) not null)")
        conn.execute("insert into alembic_version values ('2026_10_29_etl_archive')")

    with (
        patch.object(
            migrate,
            "_known_alembic_revisions",
            return_value={"2026_09_05_etl_operation_lease", "2026_09_06_wechat_sync"},
        ),
        patch.object(migrate, "backup_database") as backup,
        patch.object(migrate, "_run_alembic_cli") as cli,
    ):
        result = migrate.repair_unknown_stamped_revision(data_dir)

    assert result == {
        "action": "newer_than_package",
        "from": "2026_10_29_etl_archive",
        "to": "2026_09_06_wechat_sync",
    }
    # 不得把更新版本库的迁移戳回退到旧链。
    with sqlite3.connect(str(db)) as conn:
        assert (
            conn.execute("select version_num from alembic_version").fetchone()[0]
            == "2026_10_29_etl_archive"
        )
    backup.assert_not_called()
    cli.assert_not_called()


def test_repair_skips_without_alembic_version_table(tmp_path) -> None:
    import sqlite3

    from app.desktop_runtime import migrate

    data_dir = tmp_path / "xcagi-root"
    db_dir = data_dir / "data"
    db_dir.mkdir(parents=True)
    db = db_dir / "xcagi.db"
    with sqlite3.connect(str(db)) as conn:
        conn.execute("create table some_business_table (id integer)")

    with (
        patch.object(migrate, "_run_alembic_cli") as cli,
        patch.object(migrate, "backup_database") as backup,
    ):
        assert migrate.repair_unknown_stamped_revision(data_dir) is None

    cli.assert_not_called()
    backup.assert_not_called()


def test_revision_repair_backup_failure_blocks_upgrade_and_preserves_database(tmp_path) -> None:
    import sqlite3

    from app.desktop_runtime import migrate

    data_dir = tmp_path / "xcagi-root"
    db_dir = data_dir / "data"
    db_dir.mkdir(parents=True)
    db = db_dir / "xcagi.db"
    with sqlite3.connect(str(db)) as conn:
        conn.execute("create table alembic_version (version_num varchar(32) not null)")
        conn.execute("insert into alembic_version values ('2026_08_24_erp_hr_attendance')")
        conn.execute("create table business_data (id integer primary key)")
        conn.execute("insert into business_data values (42)")

    with (
        patch.object(migrate, "configure_desktop_environment"),
        patch.object(
            migrate,
            "_known_alembic_revisions",
            return_value={"2026_08_20_repair_products_uom", "2026_08_31_enterprise_cs_ai"},
        ),
        patch.object(migrate, "_integrity_check_ok", return_value=False) as integrity,
        patch.object(migrate, "_run_alembic_cli") as cli,
    ):
        with pytest.raises(RuntimeError, match="revision repair backup failed"):
            migrate.run_alembic_upgrade(data_dir)

    integrity.assert_called_once()
    cli.assert_not_called()
    with sqlite3.connect(str(db)) as conn:
        assert conn.execute("select version_num from alembic_version").fetchone() == (
            "2026_08_24_erp_hr_attendance",
        )
        assert conn.execute("select id from business_data").fetchall() == [(42,)]
    assert not list((data_dir / "backups").glob("xcagi-pre-revfix-*.db"))


def test_cli_backup_failure_blocks_upgrade(tmp_path, capsys) -> None:
    from app.desktop_runtime import migrate

    for extra in ([], ["--upgrade", "heads"]):
        with (
            patch.object(migrate, "configure_desktop_environment"),
            patch.object(migrate, "backup_database", return_value=None) as backup,
            patch.object(migrate, "run_alembic_upgrade") as upgrade,
        ):
            assert migrate.main(["--data-dir", str(tmp_path), "--backup", *extra]) == 1
        backup.assert_called_once()
        upgrade.assert_not_called()
        assert capsys.readouterr().out == ""


def test_cli_successful_backup_allows_upgrade(tmp_path, capsys) -> None:
    import sqlite3

    from app.desktop_runtime import migrate

    dirs = migrate.ensure_desktop_dirs(tmp_path)
    db = dirs["data"] / "xcagi.db"
    with sqlite3.connect(db) as connection:
        connection.execute("CREATE TABLE proof (id INTEGER PRIMARY KEY)")
        connection.execute("INSERT INTO proof DEFAULT VALUES")
    with (
        patch.object(migrate, "configure_desktop_environment"),
        patch.object(migrate, "run_alembic_upgrade") as upgrade,
    ):
        assert migrate.main(
            ["--data-dir", str(tmp_path), "--backup", "--version", "1.0.0", "--upgrade", "heads"]
        ) == 0
    upgrade.assert_called_once_with(str(tmp_path), "heads")
    snapshots = list(dirs["backups"].glob("xcagi-1.0.0-*.db"))
    assert len(snapshots) == 1
    assert capsys.readouterr().out.strip() == str(snapshots[0])
    with sqlite3.connect(snapshots[0]) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert connection.execute("SELECT count(*) FROM proof").fetchone() == (1,)


@pytest.mark.parametrize("valid", [True, False])
def test_hot_backup_publishes_only_after_integrity_check(tmp_path, valid) -> None:
    import sqlite3
    from contextlib import closing

    from app.desktop_runtime import migrate

    dirs = migrate.ensure_desktop_dirs(tmp_path)
    database = dirs["data"] / "xcagi.db"
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("CREATE TABLE proof (id INTEGER PRIMARY KEY)")
        connection.execute("INSERT INTO proof VALUES (42)")
    real_integrity = migrate._integrity_check_ok

    def inspect_staged(path):
        assert not list(dirs["backups"].glob("xcagi-*.db"))
        assert real_integrity(path)
        with closing(sqlite3.connect(path)) as connection:
            assert connection.execute("SELECT id FROM proof").fetchall() == [(42,)]
        return valid

    with patch.object(migrate, "_integrity_check_ok", side_effect=inspect_staged):
        result = migrate.backup_database(tmp_path, version="atomic")

    assert not list(dirs["backups"].glob(".xcagi-*"))
    if valid:
        assert result is not None
        assert list(dirs["backups"].glob("xcagi-*.db")) == [result]
        assert real_integrity(result)
    else:
        assert result is None
        assert not list(dirs["backups"].glob("xcagi-*.db"))
    with closing(sqlite3.connect(database)) as connection:
        assert connection.execute("SELECT id FROM proof").fetchall() == [(42,)]


def test_hot_backup_io_failure_keeps_existing_snapshot(tmp_path) -> None:
    import sqlite3
    from contextlib import closing

    from app.desktop_runtime import migrate

    dirs = migrate.ensure_desktop_dirs(tmp_path)
    database = dirs["data"] / "xcagi.db"
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("CREATE TABLE proof (id INTEGER PRIMARY KEY)")
        connection.execute("INSERT INTO proof VALUES (42)")
    existing = migrate.backup_database(tmp_path, version="previous")
    assert existing is not None
    real_connect = sqlite3.connect
    source = MagicMock()
    source.backup.side_effect = sqlite3.OperationalError("injected write failure")

    def connect(path, *args, **kwargs):
        if kwargs.get("uri"):
            return source
        return real_connect(path, *args, **kwargs)

    with (
        patch.object(migrate.sqlite3, "connect", side_effect=connect),
        patch.object(migrate, "cleanup_local_backups") as cleanup,
    ):
        assert migrate.backup_database(tmp_path, version="failed") is None
    source.close.assert_called_once()
    cleanup.assert_not_called()
    assert list(dirs["backups"].glob("xcagi-*.db")) == [existing]
    assert not list(dirs["backups"].glob(".xcagi-*"))
    with closing(real_connect(existing)) as connection:
        assert connection.execute("SELECT id FROM proof").fetchall() == [(42,)]

    with patch.object(migrate.tempfile, "TemporaryDirectory", side_effect=OSError("disk full")):
        assert migrate.backup_database(tmp_path, version="failed") is None
    assert list(dirs["backups"].glob("xcagi-*.db")) == [existing]
