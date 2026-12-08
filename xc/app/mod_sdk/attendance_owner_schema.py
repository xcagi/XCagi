"""Transactional upgrade of legacy account-independent unique constraints."""

import re
import sqlite3
import threading
from pathlib import Path

LEGACY_KEYS = {
    "attendance_employees": ("source_file", "employee_name", "department"),
    "attendance_departments": ("source_file", "department", "attendance_group"),
}


def quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _scope_columns(sql: str, columns: tuple[str, ...]) -> str:
    def replace(match):
        identifiers = tuple(value.strip().strip('"`[]').lower() for value in match[1].split(","))
        if identifiers == columns:
            return "(" + match[1] + ", owner_user_id)"
        return match[0]

    return re.sub(r"\(([^()]*)\)", replace, sql)


def upgrade_unique_constraints(conn: sqlite3.Connection, table: str) -> None:
    """Preserve row ids, extra columns, indexes, triggers, views and sequence values.

    The caller owns BEGIN IMMEDIATE with foreign_keys off and legacy_alter_table on.
    No pre-existing staging table is overwritten, even after an interrupted upgrade.
    """
    legacy = LEGACY_KEYS.get(table)
    if legacy is None:
        return
    legacy_indexes = set()
    for row in conn.execute(f"PRAGMA index_list({quote(table)})").fetchall():
        if (
            row[2]
            and tuple(item[2] for item in conn.execute(f"PRAGMA index_info({quote(row[1])})"))
            == legacy
        ):
            legacy_indexes.add(row[1])
    if not legacy_indexes:
        return

    original = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()[0]
    objects = conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE tbl_name=? AND type IN ('index','trigger') AND sql IS NOT NULL",
        (table,),
    ).fetchall()
    sequence = None
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='sqlite_sequence'").fetchone():
        sequence = conn.execute("SELECT seq FROM sqlite_sequence WHERE name=?", (table,)).fetchone()

    staging = table + "_owner_upgrade"
    definition = original[original.index("(") :]
    definition = _scope_columns(definition, legacy)
    conn.execute(f"CREATE TABLE {quote(staging)} " + definition)
    columns = ", ".join(
        quote(row[1]) for row in conn.execute(f"PRAGMA table_xinfo({quote(table)})") if row[6] == 0
    )
    # Only writable columns participate, in their schema order on both sides.
    # The fixed destination has the same column order as its original definition.
    conn.execute(_COPY_UPGRADE_ROWS[table].format(columns=columns))
    conn.execute(f"DROP TABLE {quote(table)}")
    conn.execute(f"ALTER TABLE {quote(staging)} RENAME TO {quote(table)}")
    for name, sql in objects:
        conn.execute(_scope_columns(sql, legacy) if name in legacy_indexes else sql)
    if sequence:
        changed = conn.execute(
            "UPDATE sqlite_sequence SET seq=MAX(seq, ?) WHERE name=?", (sequence[0], table)
        )
        if changed.rowcount == 0:
            conn.execute("INSERT INTO sqlite_sequence(name,seq) VALUES (?,?)", (table, sequence[0]))


# 历史交付 seed 的归属账号。
LEGACY_OWNER_USERNAME = "SUNBIRD"

_COPY_UPGRADE_ROWS = {
    "attendance_employees": "INSERT INTO attendance_employees_owner_upgrade SELECT {columns} FROM attendance_employees",
    "attendance_departments": "INSERT INTO attendance_departments_owner_upgrade SELECT {columns} FROM attendance_departments",
}

_OWNER_UPDATES = {
    "attendance_employees": "UPDATE attendance_employees SET owner_user_id=? WHERE owner_user_id=''",
    "attendance_departments": "UPDATE attendance_departments SET owner_user_id=? WHERE owner_user_id=''",
    "attendance_daily_records": "UPDATE attendance_daily_records SET owner_user_id=? WHERE owner_user_id=''",
}

_MIGRATE_LOCK = threading.Lock()


def migrate_owner_column(db_path: Path) -> None:
    """原子升级归属列和唯一约束；每次重查，支持同路径恢复旧数据库。"""
    with _MIGRATE_LOCK:
        if not db_path.is_file():
            return
        conn = sqlite3.connect(str(db_path), timeout=30)
        try:
            # SQLite's documented table-rebuild sequence: disable FK actions before
            # BEGIN, then verify references before committing the complete upgrade.
            conn.execute("PRAGMA foreign_keys=OFF")
            conn.execute("PRAGMA legacy_alter_table=ON")
            conn.execute("BEGIN IMMEDIATE")
            for table, update_owner in _OWNER_UPDATES.items():
                has_table = (
                    conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
                    ).fetchone()
                    is not None
                )
                if not has_table:
                    continue
                cols = {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
                if "owner_user_id" not in cols:
                    conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN owner_user_id TEXT NOT NULL DEFAULT ''"
                    )
                    params = [LEGACY_OWNER_USERNAME]
                    if (
                        table in {"attendance_employees", "attendance_departments"}
                        and "source_file" in cols
                    ):
                        # The retired XCmax writer supplied this marker without an authenticated owner.
                        update_owner += " AND source_file != ?"
                        params.append("xcmax_sync")
                    conn.execute(update_owner, params)
                if table == "attendance_employees" and "hrm_departed_at" not in cols:
                    conn.execute("ALTER TABLE attendance_employees ADD COLUMN hrm_departed_at TEXT")
                upgrade_unique_constraints(conn, table)
            if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise sqlite3.IntegrityError("attendance owner upgrade: invalid foreign key")
            conn.commit()
        except sqlite3.Error:
            conn.rollback()
            raise
        finally:
            conn.close()
