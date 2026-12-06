"""External SQLite connection utilities."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


def connect_sqlite(db_path: str) -> sqlite3.Connection:
    """Low-level writable connection for explicitly owned vector/index storage."""
    return sqlite3.connect(db_path)


@contextmanager
def sqlite_conn(db_path: str) -> Iterator[sqlite3.Connection]:
    """
    仅用于读取外部 SQLite 数据源（如微信解密库/上传库）。
    主业务数据不得通过该入口访问。
    """
    # URI escaping preserves literal ?/# in file names. mode=ro never creates a DB.
    conn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        conn.execute("PRAGMA query_only=ON")
        yield conn
    finally:
        conn.close()
