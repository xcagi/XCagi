from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

import pytest

from XCAGI import run_fastapi


@pytest.mark.parametrize("old_checkout_exists", [False, True])
def test_desktop_entry_prefers_current_checkout_from_external_cwd(tmp_path, old_checkout_exists):
    entry = Path(run_fastapi.__file__).resolve()
    current = entry.parent.parent
    old = tmp_path / "retired" / "FHD"
    if old_checkout_exists:
        (old / "app").mkdir(parents=True)
        (old / "app" / "__init__.py").write_text(
            'raise RuntimeError("retired runtime imported")\n', encoding="utf-8"
        )
    # Both roots are already present. The old launcher left their order unchanged.
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join([str(old), str(current), str(entry.parent)]),
    }
    probe = (
        "import runpy, sys; from pathlib import Path; "
        "ns = runpy.run_path(sys.argv[1]); "
        "ns['_ensure_sys_path'](); ns['_ensure_sys_path'](); "
        "import app; "
        "assert Path(app.__file__).resolve() == Path(sys.argv[2]) / 'app/__init__.py'; "
        "assert sys.path.count(sys.argv[2]) == 1"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe, str(entry), str(current)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr


def test_desktop_cli_verifies_backup_without_importing_retired_checkout(tmp_path):
    entry = Path(run_fastapi.__file__).resolve()
    old = tmp_path / "retired" / "FHD"
    (old / "app").mkdir(parents=True)
    (old / "app" / "__init__.py").write_text(
        'raise RuntimeError("retired runtime imported")\n', encoding="utf-8"
    )
    backup = tmp_path / "backup.db"
    with closing(sqlite3.connect(backup)) as db, db:
        db.execute("CREATE TABLE evidence (id INTEGER)")
    before = backup.read_bytes()
    result = subprocess.run(
        [sys.executable, str(entry), "--verify-backup", str(backup)],
        cwd=tmp_path,
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join([str(old), str(entry.parent.parent)]),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert f"XCAGI_BACKUP_VALID={backup}" in result.stdout
    assert backup.read_bytes() == before


def test_ledger_handoff_does_not_start_or_migrate_the_backend(monkeypatch, tmp_path):
    from app.infrastructure.billing import model_usage_export

    export = Mock(return_value=0)
    monkeypatch.setattr(model_usage_export, "main", export)
    bootstrap = Mock(side_effect=AssertionError("handoff must not bootstrap the application"))
    monkeypatch.setattr(run_fastapi, "_apply_desktop_bootstrap", bootstrap)
    ledger = tmp_path / "ledger with spaces.json"
    run_fastapi.main(["--desktop", "--export-model-usage-ledger", str(ledger)])
    export.assert_called_once_with(["--ledger", str(ledger), "--output", str(ledger), "--handoff"])
    bootstrap.assert_not_called()


def test_ledger_handoff_propagates_failure(monkeypatch, tmp_path):
    from app.infrastructure.billing import model_usage_export

    monkeypatch.setattr(model_usage_export, "main", Mock(side_effect=RuntimeError("pending debit")))
    with pytest.raises(RuntimeError, match="pending debit"):
        run_fastapi.main(["--export-model-usage-ledger", str(tmp_path / "ledger.json")])


def test_real_desktop_entry_exports_current_wallet_before_retiring_sqlite(monkeypatch, tmp_path):
    from app.infrastructure.billing import model_usage

    ledger = tmp_path / "ledger with spaces.json"
    monkeypatch.setenv("MODEL_USAGE_LEDGER_PATH", str(ledger))
    model_usage.set_model_wallet_balance("synthetic-user", 42)
    result = subprocess.run(
        [
            sys.executable,
            str(Path(run_fastapi.__file__)),
            "--export-model-usage-ledger",
            str(ledger),
        ],
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    assert f"XCAGI_MODEL_USAGE_HANDOFF={ledger}" in result.stdout
    assert json.loads(ledger.read_text())["wallets"]["synthetic-user"]["balance_units"] == 42
    assert not Path(f"{ledger}.sqlite3").exists()
    assert list(tmp_path.glob("ledger with spaces.json.rollback-*.sqlite3"))


def _patch_desktop_bootstrap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.utils.deployment.load_project_dotenv", lambda _path=None: None)
    monkeypatch.setattr(run_fastapi, "_apply_desktop_bootstrap", lambda _args: None)
    monkeypatch.setattr(run_fastapi, "_apply_desktop_local_market_env", lambda: None)
    monkeypatch.setattr(run_fastapi, "_ensure_sys_path", lambda: None)


def test_migrate_only_refuses_to_continue_when_existing_database_backup_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_desktop_bootstrap(monkeypatch)
    data_dir = tmp_path / "data-root"
    database = data_dir / "data" / "xcagi.db"
    database.parent.mkdir(parents=True)
    database.write_bytes(b"sqlite")

    import app.desktop_runtime.desktop_runtime_paths as desktop_paths
    from app.desktop_runtime import migrate

    # run_fastapi imports configure/ensure from desktop_runtime_paths (not paths).
    monkeypatch.setattr(desktop_paths, "configure_desktop_environment", lambda _path: None)
    monkeypatch.setattr(
        desktop_paths,
        "ensure_desktop_dirs",
        lambda _path: {"data": database.parent, "backups": database.parent.parent / "backups"},
    )
    monkeypatch.setattr(migrate, "backup_database", lambda *_args, **_kwargs: None)
    upgrade = Mock()
    monkeypatch.setattr(migrate, "run_alembic_upgrade", upgrade)

    with pytest.raises(RuntimeError, match="migration backup failed"):
        run_fastapi.main(["--migrate-only", "--backup", "--data-dir", str(data_dir)])
    upgrade.assert_not_called()


def test_migrate_only_emits_machine_readable_backup_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _patch_desktop_bootstrap(monkeypatch)
    data_dir = tmp_path / "data-root"
    database = data_dir / "data" / "xcagi.db"
    database.parent.mkdir(parents=True)
    database.write_bytes(b"sqlite")
    backup = data_dir / "backups" / "xcagi-before-update.db"
    backup.parent.mkdir(parents=True)
    backup.write_bytes(b"backup")

    import app.desktop_runtime.desktop_runtime_paths as desktop_paths
    from app.desktop_runtime import migrate

    monkeypatch.setattr(desktop_paths, "configure_desktop_environment", lambda _path: None)
    monkeypatch.setattr(
        desktop_paths,
        "ensure_desktop_dirs",
        lambda _path: {"data": database.parent, "backups": backup.parent},
    )
    monkeypatch.setattr(migrate, "backup_database", lambda *_args, **_kwargs: backup)
    upgrade = Mock()
    monkeypatch.setattr(migrate, "run_alembic_upgrade", upgrade)

    run_fastapi.main(["--migrate-only", "--backup", "--data-dir", str(data_dir)])

    assert f"XCAGI_MIGRATION_BACKUP={backup}" in capsys.readouterr().out
    upgrade.assert_called_once_with(str(data_dir))


@pytest.mark.parametrize("kind", ["valid", "corrupt", "missing", "empty"])
def test_backup_verification_is_read_only_without_bootstrap(monkeypatch, tmp_path, kind):
    backup = tmp_path / "backup space.db"
    if kind == "valid":
        with sqlite3.connect(backup) as db:
            db.execute("CREATE TABLE evidence (id INTEGER)")
    elif kind != "missing":
        backup.write_bytes(bytes(2048) if kind == "corrupt" else b"")
    before = backup.read_bytes() if backup.exists() else None
    bootstrap = Mock(side_effect=AssertionError("verification must not bootstrap"))
    monkeypatch.setattr(run_fastapi, "_apply_desktop_bootstrap", bootstrap)
    if kind == "valid":
        run_fastapi.main(["--verify-backup", str(backup)])
    else:
        with pytest.raises(SystemExit) as error:
            run_fastapi.main(["--verify-backup", str(backup)])
        assert error.value.code == 1
    assert (backup.read_bytes() if backup.exists() else None) == before
    bootstrap.assert_not_called()


def _migration_cli(root, entry, *, version="upgrade", backup=True):
    if entry == "startup":
        arguments = [
            "-c",
            "import sys; from app.desktop_runtime.migrate import ensure_startup_migration; "
            "ensure_startup_migration(sys.argv[1])",
            str(root),
        ]
    else:
        arguments = (
            ["-m", "XCAGI.run_fastapi", "--migrate-only"]
            if entry == "updater"
            else ["-m", "app.desktop_runtime.migrate", "--upgrade", "heads"]
        )
        arguments.extend(["--data-dir", str(root)])
        if backup:
            arguments.append("--backup")
    return subprocess.run(
        [sys.executable, *arguments],
        cwd=Path(__file__).resolve().parents[2],
        env={**os.environ, "XCAGI_LOCAL_BACKUP_KEEP": "1", "XCAGI_VERSION": version},
        capture_output=True,
        text=True,
        timeout=90,
    )


@pytest.mark.parametrize("entry", ["startup", "updater", "helper"])
def test_newer_sqlite_database_does_not_report_migration_success(tmp_path, entry):
    database = tmp_path / "data" / "xcagi.db"
    database.parent.mkdir()
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute("CREATE TABLE alembic_version (version_num TEXT PRIMARY KEY)")
        conn.execute("INSERT INTO alembic_version VALUES ('9999_01_01_newer_package')")
        conn.execute("CREATE TABLE customer_record (id INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO customer_record VALUES (42)")
    before = database.read_bytes()

    result = _migration_cli(tmp_path, entry)

    assert result.returncode != 0
    assert "newer than this package" in result.stderr
    assert database.read_bytes() == before


@pytest.mark.parametrize("entry", ["updater", "helper"])
@pytest.mark.parametrize("local_file", [False, True])
def test_postgresql_migration_never_issues_a_local_backup_receipt(tmp_path, entry, local_file):
    from app.desktop_runtime.database_profile import save_profile

    save_profile(
        tmp_path,
        {
            "mode": "remote",
            "remote": {"enabled": True, "database_url": "postgresql+psycopg://127.0.0.1:1/test"},
        },
    )
    database = tmp_path / "data" / "xcagi.db"
    if local_file:
        database.parent.mkdir()
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("CREATE TABLE local_history (id INTEGER PRIMARY KEY)")
            db.execute("INSERT INTO local_history VALUES (42)")
        before = database.read_bytes()

    result = _migration_cli(tmp_path, entry)

    assert result.returncode != 0
    assert "back up PostgreSQL" in result.stderr
    assert "XCAGI_MIGRATION_BACKUP=" not in result.stdout
    assert not list((tmp_path / "backups").glob("*.db"))
    if local_file:
        assert database.read_bytes() == before
    else:
        assert not database.exists()


@pytest.mark.parametrize("entry", ["updater", "helper"])
@pytest.mark.parametrize("backup_fails", [False, True])
def test_migration_cli_preserves_header_or_refuses_before_schema_write(
    tmp_path, entry, backup_fails
):
    from app.desktop_runtime.desktop_runtime_paths import ensure_desktop_dirs
    from app.desktop_runtime.migrate import backup_database

    dirs = ensure_desktop_dirs(tmp_path)
    live = dirs["data"] / "xcagi.db"
    with closing(sqlite3.connect(live)) as db, db:
        db.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY)")
        db.execute("INSERT INTO orders VALUES (47)")
    good = backup_database(tmp_path, "original")
    assert good is not None
    live.unlink()
    with closing(sqlite3.connect(live)) as db, db:
        db.execute("PRAGMA user_version=314")
        db.execute("PRAGMA application_id=2718")
    assert backup_database(tmp_path, "scheduled") is None
    assert set(dirs["backups"].glob("xcagi-*.db")) == {good}

    # An overlong component makes the real OS refuse the staging directory.
    result = _migration_cli(tmp_path, entry, version="v" * 300 if backup_fails else "upgrade")
    if backup_fails:
        assert result.returncode != 0
        assert "refusing to continue" in result.stderr
        assert set(dirs["backups"].glob("xcagi-*.db")) == {good}
        snapshot = live
    else:
        assert result.returncode == 0, result.stderr
        (snapshot,) = set(dirs["backups"].glob("xcagi-*.db")) - {good}
        receipt = f"XCAGI_MIGRATION_BACKUP={snapshot}" if entry == "updater" else str(snapshot)
        assert receipt in result.stdout.splitlines()
        with closing(sqlite3.connect(live)) as db, db:
            assert db.execute("SELECT version_num FROM alembic_version").fetchall()
    with closing(sqlite3.connect(snapshot)) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert db.execute("PRAGMA user_version").fetchone() == (314,)
        assert db.execute("PRAGMA application_id").fetchone() == (2718,)
        assert db.execute("SELECT name FROM sqlite_schema").fetchall() == []
    with closing(sqlite3.connect(good)) as db:
        assert db.execute("SELECT id FROM orders").fetchall() == [(47,)]


@pytest.mark.parametrize(
    "entry,backup",
    [
        ("updater", True),
        ("updater", False),
        ("helper", True),
        ("helper", False),
        ("startup", False),
    ],
)
def test_migration_cli_refuses_quarantined_db_across_processes(tmp_path, entry, backup):
    source = tmp_path / "data" / "xcagi.db"
    source.parent.mkdir()
    original = b"damaged existing database"
    source.write_bytes(original)
    for _ in range(2):
        result = _migration_cli(tmp_path, entry, backup=backup)
        assert result.returncode != 0
        assert "refusing to continue" in result.stderr
        assert not source.exists()
        (quarantined,) = source.parent.glob("xcagi.db.corrupt-*")
        assert quarantined.read_bytes() == original
        assert (tmp_path / "config" / "database-recovery-required").exists()
        assert list((tmp_path / "backups").glob("*.db")) == []


def test_updater_bootstraps_first_install_without_existing_database(tmp_path):
    result = _migration_cli(tmp_path, "updater")
    assert result.returncode == 0, result.stderr
    assert "XCAGI_MIGRATION_BACKUP=" not in result.stdout
    with closing(sqlite3.connect(tmp_path / "data" / "xcagi.db")) as db:
        assert db.execute("SELECT version_num FROM alembic_version").fetchall()


def test_updater_resumes_after_verified_recovery(tmp_path):
    from app.desktop_runtime.migrate import backup_database

    assert _migration_cli(tmp_path, "updater").returncode == 0
    source = tmp_path / "data" / "xcagi.db"
    with closing(sqlite3.connect(source)) as db, db:
        db.execute("CREATE TABLE recovery_order (id INTEGER PRIMARY KEY)")
        db.execute("INSERT INTO recovery_order VALUES (47)")
    assert backup_database(tmp_path, "original") is not None
    source.write_bytes(b"damaged existing database")
    result = _migration_cli(tmp_path, "updater")
    assert result.returncode == 0, result.stderr
    (snapshot,) = (
        Path(line.removeprefix("XCAGI_MIGRATION_BACKUP="))
        for line in result.stdout.splitlines()
        if line.startswith("XCAGI_MIGRATION_BACKUP=")
    )
    assert not (tmp_path / "config" / "database-recovery-required").exists()
    for path in (source, snapshot):
        with closing(sqlite3.connect(path)) as db:
            assert db.execute("SELECT id FROM recovery_order").fetchall() == [(47,)]
