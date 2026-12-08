"""Check a usage SQLite ledger's global summary against its completed receipts."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

from app.infrastructure.billing.model_usage import _usage_summary
from app.infrastructure.billing.model_usage_reconcile_files import (
    file_sha256,
    publish_verified,
    staged_source,
    workspace_stage,
)


def _summary_writes_only(action, table, column, database, source):
    if action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
        if database != "main" or table != "summary" or source is not None:
            return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def reconcile_summary(database: Path, *, apply: bool = False, immutable: bool = False) -> dict:
    """Preview or replace derived counters in an existing ledger, in one snapshot."""
    mode = "rw" if apply else "ro"
    uri = f"{database.resolve().as_uri()}?mode={mode}"
    if immutable:
        if apply:
            raise ValueError("Immutable reconciliation is read-only")
        uri += "&immutable=1"
    with closing(sqlite3.connect(uri, uri=True, timeout=30)) as db, db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.set_authorizer(_summary_writes_only)
        # Take the writer lock before reading either source to avoid a stale repair.
        db.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        if db.execute("PRAGMA user_version").fetchone()[0] not in (1, 2):
            raise ValueError("Unsupported or uninitialized usage ledger")
        tables = {
            row[0]
            for row in db.execute(
                "SELECT name FROM main.sqlite_schema WHERE type='table' AND rootpage>0 "
                "AND name IN ('entries','summary','wallets','migration')"
            )
        }
        if tables != {"entries", "summary", "wallets", "migration"}:
            raise ValueError("Missing canonical SQLite usage ledger tables")
        if immutable and db.execute("PRAGMA main.quick_check(1)").fetchone() != ("ok",):
            raise ValueError("SQLite ledger integrity check failed")
        expected = _usage_summary([])
        before = dict(db.execute("SELECT name, value FROM summary"))
        if before.keys() - expected.keys() or any(type(v) is not int for v in before.values()):
            raise ValueError("Unrecognized usage summary counters")
        for state, payload in db.execute("SELECT state, payload FROM entries"):
            if state == "pending":
                continue
            if state != "complete":
                raise ValueError("Unrecognized usage entry state")
            try:
                entry = json.loads(payload)
                if not isinstance(entry, dict):
                    raise ValueError
                contribution = _usage_summary([entry])
            except (ValueError, TypeError, OverflowError, RecursionError):
                raise ValueError("Invalid completed usage entry") from None
            for name, value in contribution.items():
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


def _plan(database, source_hash):
    report = reconcile_summary(database, immutable=True)
    material = json.dumps(["xcagi-usage-summary-v1", source_hash, report], sort_keys=True).encode()
    return {
        **report,
        "source_sha256": source_hash,
        "plan_sha256": hashlib.sha256(material).hexdigest(),
    }


def offline_summary(source, workspace, expected_plan=None):
    """Preview a frozen source or publish a verified snapshot and repaired copy."""
    with staged_source(source) as (original, digest):
        report = _plan(original, digest)
        if expected_plan is None:
            return report
        if not hmac.compare_digest(report["plan_sha256"], expected_plan):
            raise ValueError("Ledger or repair plan changed since preview")
        with workspace_stage(workspace) as stage:
            root = stage.parent
            if source.resolve() in {
                root / name for name in ("snapshot.sqlite3", "repaired.sqlite3", "restored.sqlite3")
            }:
                raise ValueError("Source must be separate from all workspace outputs")
            publish_verified(original, root / "snapshot.sqlite3", digest)
            candidate = stage / "candidate.sqlite3"
            shutil.copyfile(original, candidate)
            reconcile_summary(candidate, apply=True)
            if reconcile_summary(candidate, immutable=True)["status"] != "clean":
                raise ValueError("Post-repair reconciliation failed")
            repaired = file_sha256(candidate)
            created = publish_verified(candidate, root / "repaired.sqlite3", repaired)
        return {
            **report,
            "status": "repaired_copy" if created else "already_published",
            "snapshot_sha256": digest,
            "repaired_sha256": repaired,
        }


def restore_copy(workspace, expected_digest):
    """Publish an independent copy of a previously verified snapshot without replacing any file."""
    with staged_source(workspace / "snapshot.sqlite3") as (snapshot, digest):
        if not hmac.compare_digest(digest, expected_digest):
            raise ValueError("Snapshot differs from the supplied SHA-256")
        reconcile_summary(snapshot, immutable=True)
        with workspace_stage(workspace) as stage:
            created = publish_verified(snapshot, stage.parent / "restored.sqlite3", digest)
    return {"status": "restored_copy" if created else "already_restored", "restored_sha256": digest}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, help="Existing usage SQLite file")
    parser.add_argument("--workspace", type=Path, help="Private directory for offline copies")
    parser.add_argument("--expect", help="Reviewed plan SHA-256, or snapshot SHA-256 to restore")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--apply", action="store_true", help="Repair a new copy from a reviewed offline plan"
    )
    modes.add_argument(
        "--restore", action="store_true", help="Recover an independent snapshot copy"
    )
    args = parser.parse_args(argv)
    if (args.apply or args.restore) and not (args.workspace and args.expect):
        parser.error("--apply and --restore require --workspace and --expect")
    if (args.restore and args.database is not None) or (not args.restore and args.database is None):
        parser.error("provide --database for a report, preview or repair, and omit it for restore")
    if args.expect and not (args.apply or args.restore):
        parser.error("--expect is only used with --apply or --restore")
    if args.expect and (
        len(args.expect) != 64 or any(ch not in "0123456789abcdefABCDEF" for ch in args.expect)
    ):
        parser.error("--expect must be a 64-digit hexadecimal SHA-256")
    if args.expect:
        args.expect = args.expect.lower()
    try:
        if args.restore:
            result = restore_copy(args.workspace, args.expect)
        else:
            result = offline_summary(args.database, args.workspace, args.expect)
    except (sqlite3.Error, OSError, ValueError, OverflowError, RuntimeError) as exc:
        parser.exit(2, f"Usage summary reconciliation failed: {exc}\n")
    print(json.dumps(result, sort_keys=True))
    return int(result["status"] == "drift")


if __name__ == "__main__":
    raise SystemExit(main())
