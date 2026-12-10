"""Bind an existing roster owner namespace to a stable authenticated account.

Only a confirmed import creates a binding. Existing rows and unowned historical
imports are never reassigned; the mapping also survives a later account rename.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path


def resolve_attendance_owner(path: Path, user) -> str:
    username = str(getattr(user, "username", "") or "").strip()
    account = getattr(user, "id", None)
    tenant = getattr(user, "tenant_id", None)
    if not username or not path.is_file():
        return username
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        return resolve_owner_in_connection(conn, account=account, tenant=tenant, username=username)


def resolve_owner_in_connection(conn, *, account, tenant, username: str) -> str:
    if not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name='attendance_account_bindings'"
    ).fetchone():
        return username
    if type(account) is not int or type(tenant) is not int or account <= 0 or tenant <= 0:
        return ""
    row = conn.execute(
        "SELECT owner_key FROM attendance_account_bindings WHERE tenant_id=? AND account_id=?",
        (tenant, account),
    ).fetchone()
    if row:
        return str(row[0])
    # A reused username must not inherit the previous account's confirmed data.
    if conn.execute(
        "SELECT 1 FROM attendance_account_bindings WHERE owner_key=?", (username,)
    ).fetchone():
        return ""
    return username


def bind_attendance_owner(conn: sqlite3.Connection, binding: dict) -> None:
    """Called inside the same transaction as the first approved business rows."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS attendance_account_bindings ("
        "tenant_id INTEGER NOT NULL, account_id INTEGER NOT NULL, owner_key TEXT NOT NULL UNIQUE, "
        "PRIMARY KEY(tenant_id,account_id))"
    )
    expected = (binding["tenant_id"], binding["owner_user_id"], binding["owner_key"])
    rows = conn.execute(
        "SELECT tenant_id,account_id,owner_key FROM attendance_account_bindings "
        "WHERE (tenant_id=? AND account_id=?) OR owner_key=?",
        expected,
    ).fetchall()
    if rows and rows != [expected]:
        raise ValueError("attendance account binding changed")
    if not rows:
        conn.execute("INSERT INTO attendance_account_bindings VALUES (?,?,?)", expected)
