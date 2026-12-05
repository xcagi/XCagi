"""XCmax 双向同步数据库层（SQLite sidecar）。

该模块管理三张核心表：
  sync_changes  — 变更日志（本地产生或从服务器接收的所有变更）
  sync_outbox   — 待推送到远端服务器的本地变更队列
  sync_inbox    — 从服务器接收、待本地应用的变更队列

游标（cursor）为 sync_changes.id 自增序号，用于断线补拉。
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Generator, cast

from app.utils.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)

_DB_FILENAME = "xcmax_sync.db"
_lock = threading.Lock()
_db_path: Path | None = None


def _resolve_db_path() -> Path:
    global _db_path
    if _db_path is not None:
        return _db_path
    base_override = os.environ.get("XCAGI_DATA_DIR") or os.environ.get("DATABASE_PATH")
    if base_override:
        _db_path = Path(base_override) / "mod_dbs" / _DB_FILENAME
        _db_path.parent.mkdir(parents=True, exist_ok=True)
        return _db_path
    try:
        from app.mod_sdk.private_sqlite import resolve_mod_private_sqlite_path

        _db_path = resolve_mod_private_sqlite_path(_DB_FILENAME)
    except RECOVERABLE_ERRORS:
        base = os.environ.get("DATABASE_PATH") or os.environ.get("XCAGI_DATA_DIR") or os.getcwd()
        _db_path = Path(base) / "mod_dbs" / _DB_FILENAME
        _db_path.parent.mkdir(parents=True, exist_ok=True)
    return _db_path


@contextmanager
def _get_conn() -> Generator[sqlite3.Connection, None, None]:
    path = _resolve_db_path()
    conn = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS sync_changes (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            entity_type   TEXT NOT NULL,
            entity_id     TEXT NOT NULL,
            operation     TEXT NOT NULL CHECK(operation IN ('insert','update','delete','sync')),
            payload_json  TEXT NOT NULL DEFAULT '{}',
            version       INTEGER NOT NULL DEFAULT 1,
            actor         TEXT NOT NULL DEFAULT '',
            origin_node   TEXT NOT NULL DEFAULT 'local',
            conflict_flag INTEGER NOT NULL DEFAULT 0,
            created_at    TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS ix_sync_changes_entity
            ON sync_changes (entity_type, entity_id);

        CREATE INDEX IF NOT EXISTS ix_sync_changes_cursor
            ON sync_changes (id);

        CREATE TABLE IF NOT EXISTS sync_outbox (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            change_id     INTEGER NOT NULL REFERENCES sync_changes(id),
            entity_type   TEXT NOT NULL,
            entity_id     TEXT NOT NULL,
            operation     TEXT NOT NULL,
            payload_json  TEXT NOT NULL DEFAULT '{}',
            remote_host   TEXT NOT NULL DEFAULT '',
            status        TEXT NOT NULL DEFAULT 'pending'
                              CHECK(status IN ('pending','sent','failed','skipped')),
            retry_count   INTEGER NOT NULL DEFAULT 0,
            last_error    TEXT,
            created_at    TEXT NOT NULL,
            sent_at       TEXT
        );

        CREATE INDEX IF NOT EXISTS ix_sync_outbox_status
            ON sync_outbox (status);

        CREATE TABLE IF NOT EXISTS sync_inbox (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            remote_cursor   INTEGER,
            entity_type     TEXT NOT NULL,
            entity_id       TEXT NOT NULL,
            operation       TEXT NOT NULL,
            payload_json    TEXT NOT NULL DEFAULT '{}',
            origin_node     TEXT NOT NULL DEFAULT 'remote',
            status          TEXT NOT NULL DEFAULT 'pending'
                                CHECK(status IN ('pending','applied','conflict','skipped')),
            conflict_note   TEXT,
            received_at     TEXT NOT NULL,
            applied_at      TEXT
        );

        CREATE INDEX IF NOT EXISTS ix_sync_inbox_status
            ON sync_inbox (status);

        CREATE TABLE IF NOT EXISTS sync_meta (
            key   TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
    """
    )
    conn.commit()


def _is_rebuildable_db_error(exc: sqlite3.DatabaseError) -> bool:
    message = str(exc).strip().lower()
    return "file is not a database" in message or "database disk image is malformed" in message


def _initialize_database() -> None:
    try:
        with _get_conn() as conn:
            _ensure_schema(conn)
        return
    except sqlite3.DatabaseError as exc:
        path = _resolve_db_path()
        if not path.is_file() or not _is_rebuildable_db_error(exc):
            raise

    with _lock:
        try:
            with _get_conn() as conn:
                _ensure_schema(conn)
            return
        except sqlite3.DatabaseError as exc:
            path = _resolve_db_path()
            if not path.is_file() or not _is_rebuildable_db_error(exc):
                raise

        backup_path = path.with_name(f"{path.name}.incompatible-{time.time_ns()}.bak")
        path.replace(backup_path)
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{path}{suffix}")
            if sidecar.exists():
                sidecar.replace(Path(f"{backup_path}{suffix}"))
        logger.warning(
            "Archived incompatible XCmax sync database %s to %s; starting a fresh sidecar",
            path,
            backup_path,
        )
        with _get_conn() as conn:
            _ensure_schema(conn)


class SyncDb:
    """XCmax 同步数据库访问对象。每次操作新建连接（SQLite NullPool 风格）。"""

    def __init__(self) -> None:
        _initialize_database()

    @staticmethod
    def read_meta(key: str) -> dict[str, Any]:
        """Read JSON metadata without invoking the constructor's corruption recovery."""
        with _get_conn() as conn:
            _ensure_schema(conn)
            row = conn.execute("SELECT value FROM sync_meta WHERE key=?", (key,)).fetchone()
        if not row:
            return {}
        try:
            return cast("dict[str, Any]", json.loads(row[0] or "{}"))
        except (json.JSONDecodeError, TypeError):
            return {}

    @staticmethod
    def write_meta(key: str, value: dict[str, Any]) -> None:
        """Commit metadata using the existing sidecar connection and writer lock."""
        with _lock, _get_conn() as conn:
            _ensure_schema(conn)
            conn.execute(
                "INSERT OR REPLACE INTO sync_meta (key, value) VALUES (?, ?)",
                (key, json.dumps(value, ensure_ascii=False, default=str)),
            )
            conn.commit()

    def get_pending_inbox(self, limit: int = 200) -> list[dict[str, Any]]:
        with _get_conn() as conn:
            rows = conn.execute(
                "SELECT id, entity_type, entity_id, operation, payload_json, origin_node "
                "FROM sync_inbox WHERE status='pending' LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(row) for row in rows]

    # ------------------------------------------------------------------
    # 变更写入
    # ------------------------------------------------------------------

    def append_change(
        self,
        entity_type: str,
        entity_id: str,
        operation: str,
        payload: dict[str, Any],
        *,
        version: int = 1,
        actor: str = "system",
        origin_node: str = "local",
        enqueue_outbox: bool = True,
    ) -> int:
        """记录变更并可选写入 outbox；返回新变更的 cursor id。"""
        now = datetime.now().isoformat(timespec="seconds")
        payload_json = json.dumps(payload, ensure_ascii=False, default=str)
        with _lock, _get_conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO sync_changes
                    (entity_type, entity_id, operation, payload_json, version, actor, origin_node, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (entity_type, entity_id, operation, payload_json, version, actor, origin_node, now),
            )
            change_id = cur.lastrowid
            if enqueue_outbox and origin_node == "local":
                conn.execute(
                    """
                    INSERT INTO sync_outbox
                        (change_id, entity_type, entity_id, operation, payload_json, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (change_id, entity_type, entity_id, operation, payload_json, now),
                )
            conn.commit()
        return int(change_id or 0)

    def enqueue_inbox(
        self,
        items: list[dict[str, Any]],
        remote_cursor: int | None = None,
    ) -> int:
        """将远端变更写入 inbox，返回写入行数。"""
        now = datetime.now().isoformat(timespec="seconds")
        rows = []
        for item in items:
            rows.append(
                (
                    remote_cursor,
                    str(item.get("entity_type") or ""),
                    str(item.get("entity_id") or ""),
                    str(item.get("operation") or "sync"),
                    json.dumps(item.get("payload", {}), ensure_ascii=False, default=str),
                    str(item.get("origin_node") or "remote"),
                    now,
                )
            )
        if not rows:
            return 0
        with _lock, _get_conn() as conn:
            conn.executemany(
                """
                INSERT INTO sync_inbox
                    (remote_cursor, entity_type, entity_id, operation, payload_json, origin_node, received_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            conn.commit()
        return len(rows)

    # ------------------------------------------------------------------
    # 状态查询
    # ------------------------------------------------------------------

    def get_status(self) -> dict[str, Any]:
        with _get_conn() as conn:
            local_cursor_row = conn.execute("SELECT MAX(id) FROM sync_changes").fetchone()
            local_cursor = local_cursor_row[0] if local_cursor_row else None

            remote_cursor_row = conn.execute(
                "SELECT value FROM sync_meta WHERE key='remote_cursor'"
            ).fetchone()
            remote_cursor = int(remote_cursor_row[0]) if remote_cursor_row else None

            last_sync_row = conn.execute(
                "SELECT value FROM sync_meta WHERE key='last_sync_at'"
            ).fetchone()
            last_sync_at = last_sync_row[0] if last_sync_row else None

            outbox_count = conn.execute(
                "SELECT COUNT(*) FROM sync_outbox WHERE status='pending'"
            ).fetchone()[0]
            conflict_count = conn.execute(
                "SELECT COUNT(*) FROM sync_inbox WHERE status='conflict'"
            ).fetchone()[0]

        healthy = outbox_count == 0 and conflict_count == 0
        return {
            "healthy": healthy,
            "local_cursor": local_cursor,
            "remote_cursor": remote_cursor,
            "outbox_count": outbox_count,
            "conflict_count": conflict_count,
            "last_sync_at": last_sync_at,
        }

    def get_changes(
        self,
        since_cursor: int = 0,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        with _get_conn() as conn:
            rows = conn.execute(
                """
                SELECT id, entity_type, entity_id, operation, payload_json,
                       version, actor, origin_node, conflict_flag, created_at
                FROM sync_changes WHERE id > ? ORDER BY id LIMIT ?
                """,
                (since_cursor, limit),
            ).fetchall()
        result = []
        for row in rows:
            d = dict(row)
            try:
                d["payload"] = json.loads(d.pop("payload_json") or "{}")
            except RECOVERABLE_ERRORS:
                d["payload"] = {}
            result.append(d)
        return result

    def get_pending_outbox(self, limit: int = 100) -> list[dict[str, Any]]:
        with _get_conn() as conn:
            rows = conn.execute(
                """
                SELECT id, change_id, entity_type, entity_id, operation, payload_json, remote_host
                FROM sync_outbox WHERE status='pending' ORDER BY id LIMIT ?
                """,
                (limit,),
            ).fetchall()
        result = []
        for row in rows:
            d = dict(row)
            try:
                d["payload"] = json.loads(d.pop("payload_json") or "{}")
            except RECOVERABLE_ERRORS:
                d["payload"] = {}
            result.append(d)
        return result

    def mark_outbox_sent(self, outbox_id: int) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with _lock, _get_conn() as conn:
            conn.execute(
                "UPDATE sync_outbox SET status='sent', sent_at=? WHERE id=?",
                (now, outbox_id),
            )
            conn.commit()

    def mark_outbox_failed(self, outbox_id: int, error: str, retry: bool = True) -> None:
        with _lock, _get_conn() as conn:
            conn.execute(
                """
                UPDATE sync_outbox
                SET status=?, retry_count=retry_count+1, last_error=?
                WHERE id=?
                """,
                ("pending" if retry else "failed", error, outbox_id),
            )
            conn.commit()

    def update_remote_cursor(self, cursor: int) -> None:
        with _lock, _get_conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO sync_meta (key, value) VALUES ('remote_cursor', ?)",
                (str(cursor),),
            )
            now = datetime.now().isoformat(timespec="seconds")
            conn.execute(
                "INSERT OR REPLACE INTO sync_meta (key, value) VALUES ('last_sync_at', ?)",
                (now,),
            )
            conn.commit()

    @staticmethod
    def list_conflicts(limit: int) -> list[dict[str, Any]]:
        with _get_conn() as conn:
            rows = conn.execute(
                "SELECT id, entity_type, entity_id, operation, conflict_note, received_at "
                "FROM sync_inbox WHERE status='conflict' ORDER BY id DESC LIMIT ?",
                (max(1, min(limit, 500)),),
            ).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def get_conflict(inbox_id: int) -> dict[str, Any] | None:
        with _get_conn() as conn:
            row = conn.execute(
                "SELECT id, entity_type, entity_id, operation, payload_json FROM sync_inbox "
                "WHERE id=? AND status='conflict'",
                (inbox_id,),
            ).fetchone()
        return dict(row) if row is not None else None

    @staticmethod
    def resolve_conflict(inbox_id: int, *, applied: bool) -> bool:
        # Compare-and-set prevents concurrent decisions from overwriting each other.
        with _lock, _get_conn() as conn:
            cursor = conn.execute(
                "UPDATE sync_inbox SET status=?, applied_at=? WHERE id=? AND status='conflict'",
                (
                    "applied" if applied else "skipped",
                    datetime.now().isoformat(timespec="seconds") if applied else None,
                    inbox_id,
                ),
            )
            conn.commit()
            return cursor.rowcount == 1

    @staticmethod
    def matches_local_change(row: dict[str, Any]) -> bool:
        """Compare the original server-created receipt, including its revision metadata."""
        with _get_conn() as conn:
            candidates = conn.execute(
                "SELECT c.payload_json FROM sync_changes c JOIN sync_outbox o ON o.change_id=c.id "
                "WHERE c.entity_type=? AND c.entity_id=? AND c.operation=? AND c.origin_node='local' "
                "AND o.entity_type=c.entity_type AND o.entity_id=c.entity_id AND o.operation=c.operation",
                (row["entity_type"], row["entity_id"], row["operation"]),
            )
            payload = json.dumps(json.loads(row["payload_json"]), sort_keys=True)
            return any(
                json.dumps(json.loads(candidate[0]), sort_keys=True) == payload
                for candidate in candidates
            )

    def mark_inbox_applied(self, inbox_id: int) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with _lock, _get_conn() as conn:
            conn.execute(
                "UPDATE sync_inbox SET status='applied', applied_at=? WHERE id=?",
                (now, inbox_id),
            )
            conn.commit()

    def mark_inbox_conflict(self, inbox_id: int, note: str) -> None:
        with _lock, _get_conn() as conn:
            conn.execute(
                "UPDATE sync_inbox SET status='conflict', conflict_note=? WHERE id=?",
                (note, inbox_id),
            )
            conn.commit()
