"""Read-only inventory of legacy personnel/department sync rows for #461.

Run on authorized local SQLite backups, never publish the output. The source
marker and duplicate keys identify review candidates, not authoritative facts.
No migration, deletion, schema repair, or ownership assignment is performed.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

MARKER = "xcmax_sync"
KEYS = {
    "attendance_employees": ("employee_name", "department", "employee_no", "user_id"),
    "attendance_departments": ("department", "main_department", "attendance_group"),
    "products": ("model_number", "name", "unit", "specification", "price"),
    "customers": ("customer_name", "contact_person", "contact_phone", "address", "purchase_unit"),
}
ROSTER_FIELDS = {
    "attendance_employees": (
        "employee_name",
        "department",
        "main_department",
        "attendance_group",
        "employee_no",
        "position",
        "user_id",
    ),
    "attendance_departments": ("department", "main_department", "attendance_group"),
}


@contextmanager
def read_snapshot(path: Path):
    path = path.resolve(strict=True)
    if not path.is_file():
        raise ValueError("Expected a SQLite backup file")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        if conn.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
            raise ValueError("SQLite integrity check failed; preserve the original")
        yield conn


def inventory(path: Path) -> dict:
    """Report candidate counts and local row IDs, never names or payloads."""
    result = {}
    with read_snapshot(path) as conn:
        for table, keys in KEYS.items():
            columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
            if not {"id", "source_file", *keys} <= columns:
                result[table] = {"status": "schema_unverified"}
                continue
            scope = tuple(col for col in ("tenant_id", "owner_user_id") if col in columns)
            grouping = ", ".join((*scope, *keys))
            tagged_ids = [
                row[0]
                for row in conn.execute(
                    f"SELECT id FROM {table} WHERE source_file=? ORDER BY id", (MARKER,)
                )
            ]
            groups, excess = conn.execute(
                f"SELECT COUNT(*), COALESCE(SUM(n-1),0) FROM "
                f"(SELECT COUNT(*) AS n FROM {table} WHERE source_file=? "
                f"GROUP BY {grouping} HAVING COUNT(*)>1)",
                (MARKER,),
            ).fetchone()
            result[table] = {
                "status": "review_required" if tagged_ids else "no_marker_found",
                "tagged_row_ids": tagged_ids,
                "tagged_rows": len(tagged_ids),
                "candidate_duplicate_groups": groups,
                "candidate_excess_rows": excess,
                "scope_columns": list(scope),
            }
    return {"status": "inventory_only", "tables": result}


def inbox_inventory(path: Path) -> list[dict]:
    with read_snapshot(path) as conn:
        return [
            {"entity_type": entity, "operation": operation, "status": status, "count": count}
            for entity, operation, status, count in conn.execute(
                "SELECT entity_type, operation, status, COUNT(*) FROM sync_inbox "
                "WHERE entity_type IN ('personnel', 'department') "
                "GROUP BY entity_type, operation, status "
                "ORDER BY entity_type, operation, status"
            )
        ]


def compare_roster(historical_db: Path, managed_db: Path, managed_owner: str) -> dict:
    """Compare tagged payloads with a single managed roster, without assigning ownership."""
    if not managed_owner.strip():
        raise ValueError("A managed roster owner is required")
    result = {}
    with read_snapshot(historical_db) as history, read_snapshot(managed_db) as managed:
        for table, fields in ROSTER_FIELDS.items():
            historical_columns = {r[1] for r in history.execute(f"PRAGMA table_info({table})")}
            managed_columns = {r[1] for r in managed.execute(f"PRAGMA table_info({table})")}
            if not {"id", "source_file", *fields} <= historical_columns:
                result[table] = {"status": "historical_schema_unverified"}
                continue
            if not {"owner_user_id", "source_file", *fields} <= managed_columns:
                result[table] = {"status": "managed_schema_unverified"}
                continue

            selected = ", ".join(fields)
            # Byte-exact payloads. Imported databases can have NOCASE column collations.
            grouped = ", ".join(f"{field} COLLATE BINARY" for field in fields)
            candidates = {
                row[:-1]: row[-1]
                for row in managed.execute(
                    f"SELECT {selected}, COUNT(*) FROM {table} "
                    "WHERE owner_user_id COLLATE BINARY = ? AND trim(source_file) != '' "
                    f"AND source_file != ? GROUP BY {grouped}",
                    (managed_owner, MARKER),
                )
            }
            rows = []
            for row in history.execute(
                f"SELECT id, {selected} FROM {table} WHERE source_file=? ORDER BY id", (MARKER,)
            ):
                if not str(row[1] or "").strip():
                    rows.append({"historical_id": row[0], "status": "identity_missing"})
                    continue
                count = candidates.get(row[1:], 0)
                status = {0: "no_candidate", 1: "single_candidate"}.get(
                    count, "multiple_candidates"
                )
                rows.append({"historical_id": row[0], "status": status, "payload_matches": count})
            result[table] = {
                "status": "review_required" if rows else "no_marker_found",
                "rows": rows,
            }
    return {"status": "ownership_unverified", "tables": result}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path, help="Explicit historical SQLite backup")
    parser.add_argument("--sync-db", type=Path, help="Optional corresponding sync ledger backup")
    parser.add_argument("--managed-db", type=Path, help="Official attendance roster SQLite backup")
    parser.add_argument("--managed-owner", help="Target managed roster account username")
    args = parser.parse_args()
    if (args.managed_db is None) != (args.managed_owner is None) or (
        args.managed_owner is not None and not args.managed_owner.strip()
    ):
        parser.error("--managed-db and a nonempty --managed-owner are required together")
    report = inventory(args.db)
    if args.managed_db is not None:
        report["roster_comparison"] = compare_roster(args.db, args.managed_db, args.managed_owner)
    if args.sync_db is not None:
        report["inbox"] = inbox_inventory(args.sync_db)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
