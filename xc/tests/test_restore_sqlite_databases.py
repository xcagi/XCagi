"""Manual restore must validate snapshots before replacing local database files."""

import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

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


@pytest.mark.parametrize("existing", [False, True])
def test_second_install_failure_restores_every_original(paths, monkeypatch, existing):
    source, target, backup = paths
    _seed(source / "inventory.db", 2)
    _seed(target / "inventory.db", 8)
    if not existing:
        (target / "products.db").unlink()
    before = {path.name: path.read_bytes() for path in target.iterdir()}
    replace = os.replace
    failed = False

    def fail_second(src, dst):
        nonlocal failed
        if Path(dst) == target / "inventory.db" and not failed:
            failed = True
            raise OSError("injected second-install failure")
        return replace(src, dst)

    monkeypatch.setattr(restore.os, "replace", fail_second)
    with pytest.raises(OSError, match="second-install"):
        restore.restore_from_directory(source, backup, include_units=False)
    assert failed
    assert {path.name: path.read_bytes() for path in target.iterdir()} == before
    for name, data in before.items():
        assert (backup / name).read_bytes() == data


def test_rollback_failure_reports_retained_original_backups(paths, monkeypatch):
    source, target, backup = paths
    _seed(source / "inventory.db", 2)
    _seed(target / "inventory.db", 8)
    before = {path.name: path.read_bytes() for path in target.iterdir()}
    replace = os.replace
    failed = False

    def fail_install_and_rollback(src, dst):
        nonlocal failed
        if Path(dst) == target / "inventory.db":
            failed = True
            raise OSError("disk unavailable")
        if failed and Path(dst) == target / "products.db":
            raise OSError("rollback also unavailable")
        return replace(src, dst)

    monkeypatch.setattr(restore.os, "replace", fail_install_and_rollback)
    with pytest.raises(RuntimeError, match="回滚未完成") as error:
        restore.restore_from_directory(source, backup, include_units=False)
    assert str(backup) in str(error.value)
    for name, data in before.items():
        assert (backup / name).read_bytes() == data


def _units(paths, monkeypatch):
    source, target, _ = paths
    source_units = source / "unit_databases"
    target_units = target / "unit_databases"
    source_units.mkdir()
    target_units.mkdir()
    _seed(source_units / "team.db", 1)
    _seed(target_units / "team.db", 9)
    (source_units / "notes.txt").write_text("incoming metadata")
    (target_units / "notes.txt").write_text("original metadata")
    monkeypatch.setattr(restore, "get_base_dir", lambda: str(target))
    return source_units, target_units


def test_unit_directory_uses_committed_snapshots_and_preserves_original_bytes(paths, monkeypatch):
    source, target, backup = paths
    source_units, target_units = _units(paths, monkeypatch)
    before = {path.name: path.read_bytes() for path in target_units.iterdir()}
    with closing(sqlite3.connect(source_units / "team.db")) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute("INSERT INTO t VALUES (2)")
        conn.commit()
        restore.restore_from_directory(source, backup, include_units=True)
        assert not any(path.name.endswith(("-wal", "-shm")) for path in target_units.rglob("*"))
        assert _rows(target_units / "team.db") == [(1,), (2,)]
    assert _rows(target / "products.db") == [(1,)]
    (original_units,) = backup.glob("unit_databases_existing_*")
    assert {path.name: path.read_bytes() for path in original_units.iterdir()} == before
    assert (target_units / "notes.txt").read_text() == "incoming metadata"


def test_invalid_unit_source_is_rejected_before_any_target_changes(paths, monkeypatch):
    source, target, backup = paths
    source_units, target_units = _units(paths, monkeypatch)
    (source_units / "bad.db").write_bytes(b"not sqlite")
    before_main = (target / "products.db").read_bytes()
    before_units = {path.name: path.read_bytes() for path in target_units.iterdir()}
    with pytest.raises((sqlite3.Error, ValueError)):
        restore.restore_from_directory(source, backup, include_units=True)
    assert (target / "products.db").read_bytes() == before_main
    assert {path.name: path.read_bytes() for path in target_units.iterdir()} == before_units


def test_unit_install_failure_rolls_back_main_files_and_original_directory(paths, monkeypatch):
    source, target, backup = paths
    _, target_units = _units(paths, monkeypatch)
    before_main = (target / "products.db").read_bytes()
    before_units = {path.name: path.read_bytes() for path in target_units.iterdir()}
    replace, copytree = os.replace, restore.shutil.copytree
    failed = False

    def fail_once(src, dst, action, *args, **kwargs):
        nonlocal failed
        if Path(dst) == target_units and not failed:
            failed = True
            raise OSError("injected unit-install failure")
        return action(src, dst, *args, **kwargs)

    monkeypatch.setattr(restore.os, "replace", lambda src, dst: fail_once(src, dst, replace))
    monkeypatch.setattr(
        restore.shutil, "copytree", lambda src, dst, *a, **k: fail_once(src, dst, copytree, *a, **k)
    )
    with pytest.raises(OSError, match="unit-install"):
        restore.restore_from_directory(source, backup, include_units=True)
    assert failed
    assert (target / "products.db").read_bytes() == before_main
    assert {path.name: path.read_bytes() for path in target_units.iterdir()} == before_units


@pytest.mark.parametrize("overlap", ["duplicate", "nested"])
def test_overlapping_targets_are_rejected_before_any_mutation(paths, monkeypatch, overlap):
    source, target, backup = paths
    source_units, target_units = _units(paths, monkeypatch)
    before = {
        str(path.relative_to(target)): path.read_bytes()
        for path in target.rglob("*")
        if path.is_file()
    }
    if overlap == "duplicate":
        pairs = [(source / "products.db", target / "products.db")] * 2
        units = None
    else:
        pairs = [(source / "products.db", target_units / "products.db")]
        units = (source_units, target_units)
    with pytest.raises(ValueError, match="目标相同或相互包含"):
        restore._restore_files(pairs, backup, units)
    assert {
        str(path.relative_to(target)): path.read_bytes()
        for path in target.rglob("*")
        if path.is_file()
    } == before


@pytest.mark.parametrize("location", ["source", "target"])
@pytest.mark.parametrize("nested", [False, True])
def test_backup_directory_cannot_be_inside_restored_directory(paths, monkeypatch, location, nested):
    source, target, _ = paths
    source_units, target_units = _units(paths, monkeypatch)
    backup = source_units if location == "source" else target_units
    if nested:
        backup = backup / "saved-originals"
    before = {
        str(path): path.read_bytes()
        for root in (source, target)
        for path in root.rglob("*")
        if path.is_file()
    }
    with pytest.raises(ValueError, match="预备份目录与恢复源或目标重叠"):
        restore.restore_from_directory(source, backup, include_units=True)
    assert {
        str(path): path.read_bytes()
        for root in (source, target)
        for path in root.rglob("*")
        if path.is_file()
    } == before
    if nested:
        assert not backup.exists()


@pytest.mark.parametrize("invalid", [False, True])
@pytest.mark.parametrize("mode", ["file", "directory", "appdata"])
def test_original_cli_exit_code_and_independent_readback(tmp_path, invalid, mode):
    target = tmp_path / "runtime"
    target.mkdir()
    env = {**os.environ, "XCAGI_DATA_DIR": str(target), "XCAGI_DESKTOP_DATA_DIR": str(target)}
    if mode == "file":
        names = ["xcagi.db"]
        source = tmp_path / "backup.db"
        arguments = ["--from", str(source), "--as", names[0]]
    else:
        names = ["products.db", "inventory.db"]
        source_dir = tmp_path / "packaged" / "XCAGI"
        source_dir.mkdir(parents=True)
        _seed(source_dir / names[0], 1)
        source = source_dir / names[1]
        arguments = ["--from", str(source_dir), "--no-unit-databases"]
        if mode == "appdata":
            env["APPDATA"] = str(source_dir.parent)
            arguments = ["--from-appdata", "--no-unit-databases"]
    for name in names:
        _seed(target / name, 9)
    if invalid:
        source.write_bytes(b"invalid sqlite")
    else:
        _seed(source, 1)
    before = {name: (target / name).read_bytes() for name in names}
    process = subprocess.run(
        [sys.executable, str(Path(restore.__file__).resolve()), *arguments],
        cwd=Path(restore.__file__).resolve().parents[1],
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert process.returncode == (1 if invalid else 0), process.stdout + process.stderr
    if invalid:
        assert "完成。" not in process.stdout
        assert {name: (target / name).read_bytes() for name in names} == before
    else:
        assert "完成。" in process.stdout
        for name in names:
            assert _rows(target / name) == [(1,)]
            (saved,) = target.glob(f"db_backup_before_restore_*/{name}")
            assert saved.read_bytes() == before[name] and _rows(saved) == [(9,)]
