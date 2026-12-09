"""Database helpers for the desktop runtime."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from .desktop_runtime_paths import ensure_desktop_dirs, sqlite_database_url


def configure_sqlite_defaults(data_dir: str | os.PathLike[str] | None = None) -> str:
    """Apply the explicit desktop profile, defaulting to SQLite on a new install."""
    from .database_profile import apply_database_profile_to_env

    dirs = ensure_desktop_dirs(data_dir)
    apply_database_profile_to_env(dirs["root"], local_sqlite_url=sqlite_database_url(dirs["root"]))
    os.environ.setdefault("DATABASE_PATH", str(dirs["data"]))
    return os.environ["DATABASE_URL"]


def database_file(data_dir: str | os.PathLike[str] | None = None) -> Path:
    return ensure_desktop_dirs(data_dir)["data"] / "xcagi.db"


def has_recoverable_tables(connection: sqlite3.Connection) -> bool:
    return connection.execute(
        "SELECT 1 FROM sqlite_schema WHERE type = 'table' "
        "AND name NOT GLOB 'sqlite_*' LIMIT 1"
    ).fetchone() is not None


def _pragma_ok(
    db_path: Path, pragma: str, *, require_tables: bool = False,
    raise_on_unavailable: bool = False,
) -> bool:
    """跑指定 PRAGMA 校验，结果恰为 'ok' 时返回 True。"""
    conn = None
    try:
        conn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
        if require_tables and not has_recoverable_tables(conn):
            return False
        result = conn.execute(pragma).fetchone()
        if raise_on_unavailable and not result:
            raise sqlite3.OperationalError("database check returned no result")
        return bool(result) and result[0] == "ok"
    except sqlite3.Error as exc:
        # Only native corruption codes authorize quarantining the live database.
        code = getattr(exc, "sqlite_errorcode", None)
        if raise_on_unavailable and (
            not isinstance(code, int)
            or code & 0xFF not in {sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB}
        ):
            raise
        return False
    finally:
        if conn is not None:
            conn.close()


def integrity_check_ok(db_path: Path) -> bool:
    """跑 PRAGMA integrity_check，返回 True 当且仅当结果为 'ok'。"""
    return _pragma_ok(db_path, "PRAGMA integrity_check")


def quick_check_ok(db_path: Path) -> bool:
    """跑 PRAGMA quick_check（启动时用，比 integrity_check 快）。"""
    return _pragma_ok(db_path, "PRAGMA quick_check")


def quick_check_for_recovery(db_path: Path) -> bool:
    """False means confirmed corruption; unavailable checks raise instead."""
    return _pragma_ok(db_path, "PRAGMA quick_check", raise_on_unavailable=True)


def valid_backup_snapshot(path: Path, *, full_check: bool = False) -> bool:
    """Recognize a readable snapshot that the desktop recovery path can use."""
    try:
        return path.is_file() and _pragma_ok(
            path, "PRAGMA integrity_check" if full_check else "PRAGMA quick_check", require_tables=True
        )
    except OSError:
        return False
