"""Read-only pytest diagnostics for a real SQLite lock failure.

No transaction/timeout changes, SQL text/parameters, frame locals, or per-test dumps.
Load as a pytest plugin; its failure record is captured in pytest's stderr output.
"""

from __future__ import annotations

import collections
import json
import sqlite3
import sys
import threading
import time
import traceback

from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.pool import Pool

_guard = threading.RLock()
_active: dict[int, dict] = {}
_drivers: dict[int, dict] = {}
_node = ""
_operations = {
    "SELECT",
    "INSERT",
    "UPDATE",
    "DELETE",
    "BEGIN",
    "COMMIT",
    "ROLLBACK",
    "SAVEPOINT",
    "RELEASE",
    "PRAGMA",
    "CREATE",
    "ALTER",
    "DROP",
    "WITH",
}


def pytest_runtest_logstart(nodeid, location):
    global _node
    _node = nodeid


def pytest_report_header(config):
    return f"SQLite lock observer: Python {sys.version.split()[0]}, SQLite {sqlite3.sqlite_version}"


@event.listens_for(Pool, "connect")
def _connected(driver, _record):
    if not isinstance(driver, sqlite3.Connection):
        return
    cursor = driver.cursor()
    try:
        timeout = cursor.execute("PRAGMA busy_timeout").fetchone()[0]
    finally:
        cursor.close()
    with _guard:
        _drivers[id(driver)] = {
            "busy_timeout": timeout,
            "isolation_level": driver.isolation_level,
            "sqlite_version": sqlite3.sqlite_version,
        }


def _observe(connection, operation):
    dbapi_connection = connection._dbapi_connection
    if dbapi_connection is None:
        return
    driver = dbapi_connection.driver_connection
    if not isinstance(driver, sqlite3.Connection):
        return
    with _guard:
        row = _active.setdefault(
            id(connection),
            {
                "driver": driver,
                "driver_id": id(driver),
                "first_seen_node": _node,
                "history": collections.deque(maxlen=16),
            },
        )
        row.update(
            thread=threading.current_thread().name,
            thread_id=threading.get_ident(),
            database=str(connection.engine.url.database or "").split("?", 1)[0],
            engine_id=id(connection.engine),
            operation=operation,
            at=time.monotonic(),
            in_transaction=driver.in_transaction,
        )
        row["history"].append(
            {
                "operation": operation,
                "at": row["at"],
                "in_transaction": driver.in_transaction,
                "node": _node,
            }
        )


@event.listens_for(Engine, "before_cursor_execute")
def _before(connection, _cursor, statement, _parameters, _context, _many):
    token = statement.lstrip().split(None, 1)[0].upper() if statement.strip() else ""
    _observe(connection, token if token in _operations else "OTHER")


@event.listens_for(Engine, "commit")
def _committing(connection):
    _observe(connection, "COMMIT")


@event.listens_for(Engine, "rollback")
def _rolling_back(connection):
    _observe(connection, "ROLLBACK")


@event.listens_for(Pool, "checkin")
def _checked_in(driver, _record):
    with _guard:
        for key in [key for key, row in _active.items() if row["driver_id"] == id(driver)]:
            del _active[key]


@event.listens_for(Pool, "close")
def _closed(driver, _record):
    _checked_in(driver, _record)
    with _guard:
        _drivers.pop(id(driver), None)


@event.listens_for(Engine, "handle_error")
def _failed(context):
    original = context.original_exception
    code = getattr(original, "sqlite_errorcode", None)
    if not isinstance(code, int):
        return
    with _guard:
        row = _active.get(id(context.connection))
        if row is not None:
            row["history"].append(
                {
                    "operation": "SQLITE_ERROR",
                    "at": time.monotonic(),
                    "node": _node,
                    "error_code": code,
                    "error_name": getattr(original, "sqlite_errorname", None),
                }
            )
    if code & 0xFF not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return
    frames = sys._current_frames()
    with _guard:
        rows = []
        for key, row in _active.items():
            item = {name: value for name, value in row.items() if name not in ("driver", "history")}
            item["history"] = list(row["history"])
            item["connection_id"] = key
            item["driver_properties"] = _drivers.get(row["driver_id"])
            try:
                item["in_transaction_now"] = row["driver"].in_transaction
            except sqlite3.Error:
                item["in_transaction_now"] = "unavailable"
            frame = frames.get(row["thread_id"])
            item["stack"] = (
                [
                    {"file": entry.filename, "line": entry.lineno, "function": entry.name}
                    for entry in traceback.extract_stack(frame)[-32:]
                ]
                if frame
                else []
            )
            rows.append(item)
        record = {
            "kind": "sqlite_lock_observation",
            "node": _node,
            "error_code": code,
            "error_name": getattr(original, "sqlite_errorname", None),
            "failed_connection_id": id(context.connection),
            "connections": rows,
        }
    sys.stderr.write("SQLITE_LOCK_OBSERVATION " + json.dumps(record) + "\n")
