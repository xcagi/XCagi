"""Check a usage SQLite ledger's global summary against its completed receipts."""

from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from app.infrastructure.billing.model_usage import _usage_summary


def _summary_writes_only(action, table, column, database, source):
    if action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
        if database != "main" or table != "summary" or source is not None:
            return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def reconcile_summary(database: Path, *, apply: bool = False) -> dict:
    """Preview or replace derived counters in an existing ledger, in one snapshot."""
    mode = "rw" if apply else "ro"
    uri = f"{database.resolve().as_uri()}?mode={mode}"
    with closing(sqlite3.connect(uri, uri=True, timeout=30)) as db, db:
        db.set_authorizer(_summary_writes_only)
        # Take the writer lock before reading either source to avoid a stale repair.
        db.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        if db.execute("PRAGMA user_version").fetchone()[0] not in (1, 2):
            raise ValueError("Unsupported or uninitialized usage ledger")
        expected = _usage_summary([])
        before = dict(db.execute("SELECT name, value FROM summary"))
        if before.keys() - expected.keys() or any(type(v) is not int for v in before.values()):
            raise ValueError("Unrecognized usage summary counters")
        for state, payload in db.execute("SELECT state, payload FROM entries"):
            if state == "pending":
                continue
            if state != "complete":
                raise ValueError("Unrecognized usage entry state")
            entry = json.loads(payload)
            if not isinstance(entry, dict):
                raise ValueError("Invalid completed usage entry")
            for name, value in _usage_summary([entry]).items():
                expected[name] += value
        differences = {
            name: {"stored": before.get(name), "expected": value}
            for name, value in expected.items()
            if before.get(name) != value
        }
        status = "clean"
        if differences:
            status = "drift"
            if apply:
                db.executemany(
                    "INSERT INTO summary(name,value) VALUES(?,?) "
                    "ON CONFLICT(name) DO UPDATE SET value=excluded.value",
                    [(name, expected[name]) for name in differences],
                )
                if dict(db.execute("SELECT name, value FROM summary")) != expected:
                    raise RuntimeError("Usage summary repair could not be verified")
                status = "repaired"
        return {"status": status, "expected": expected, "differences": differences}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, type=Path, help="Existing usage SQLite file")
    parser.add_argument("--apply", action="store_true", help="Replace mismatched summary counters")
    args = parser.parse_args(argv)
    try:
        result = reconcile_summary(args.database, apply=args.apply)
    except (sqlite3.Error, OSError, ValueError, OverflowError, RuntimeError) as exc:
        parser.exit(2, f"Usage summary reconciliation failed: {exc}\n")
    print(json.dumps(result, sort_keys=True))
    return int(result["status"] == "drift")


if __name__ == "__main__":
    raise SystemExit(main())
