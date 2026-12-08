"""Regression contracts for legacy column repairs used by the admin login path.

The login path reads account license columns from ``users`` and the verified
trial column from ``sessions``. A historical database that predates those
columns fails the login query outright, which the admin guard reports as
"logged out". The repair lists must therefore cover every column the login
chain reads, and each column must be repaired on the table that actually owns
it — a column listed under the wrong table is never created, so the login
failure returns even though the repair code is present.
"""

from __future__ import annotations

import inspect as py_inspect
import logging
import re
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, text

from app.db.bootstrap.column_repairs import LegacyColumnRepairs


def _repair_source() -> str:
    module = py_inspect.getsourcefile(LegacyColumnRepairs)
    assert module is not None
    return Path(module).read_text(encoding="utf-8")


def _listed_columns(source: str, method: str) -> set[str]:
    body = source.split(f"def {method}(", 1)[1]
    body = body.split("\n    def ", 1)[0]
    return set(re.findall(r'\("([a-z0-9_]+)",\s*"[A-Z0-9()]+"', body))


def _orm_column_owner() -> dict[str, str]:
    """Map each ORM column to the table that declares it."""
    from app.db.models import user as user_models

    owners: dict[str, str] = {}
    for name in dir(user_models):
        obj = getattr(user_models, name)
        table = getattr(obj, "__tablename__", None)
        if not table:
            continue
        for column in getattr(obj, "__table__", type("T", (), {"columns": []})).columns:
            owners.setdefault(column.name, table)
    return owners


def test_login_chain_columns_are_repaired_on_their_owning_table():
    source = _repair_source()
    users_columns = _listed_columns(source, "ensure_user_profile_columns")
    sessions_columns = _listed_columns(source, "ensure_sessions_account_meta_columns")
    owners = _orm_column_owner()

    for column in ("account_license_plan_id", "account_license_expires_at"):
        assert owners[column] == "users"
        assert column in users_columns, f"{column} must be repaired on users"

    assert owners["verified_trial_expires_at"] == "sessions"
    assert "verified_trial_expires_at" in sessions_columns, (
        "verified_trial_expires_at must be repaired on sessions"
    )
    assert "verified_trial_expires_at" not in users_columns, (
        "verified_trial_expires_at belongs to sessions; repairing it on users "
        "leaves the login query failing"
    )


def test_repair_adds_the_missing_columns_to_a_legacy_database():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY)"))
        connection.execute(text("CREATE TABLE sessions (id INTEGER PRIMARY KEY)"))

    repairs = LegacyColumnRepairs(inspect=inspect, logger=logging.getLogger("test"))
    repairs.ensure_user_profile_columns(engine)
    repairs.ensure_sessions_account_meta_columns(engine)

    inspector = inspect(engine)
    user_columns = {column["name"] for column in inspector.get_columns("users")}
    session_columns = {column["name"] for column in inspector.get_columns("sessions")}

    assert {"account_license_plan_id", "account_license_expires_at"} <= user_columns
    assert "verified_trial_expires_at" in session_columns
    engine.dispose()


@pytest.mark.parametrize(
    ("method", "table", "column"),
    [
        ("ensure_user_profile_columns", "users", "account_license_plan_id"),
        ("ensure_user_profile_columns", "users", "account_license_expires_at"),
        ("ensure_sessions_account_meta_columns", "sessions", "verified_trial_expires_at"),
    ],
)
def test_repair_is_idempotent_for_an_already_repaired_database(method, table, column):
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        connection.execute(text(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)"))
        connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} VARCHAR(64)"))

    repairs = LegacyColumnRepairs(inspect=inspect, logger=logging.getLogger("test"))
    getattr(repairs, method)(engine)

    inspector = inspect(engine)
    columns = [item["name"] for item in inspector.get_columns(table)]
    assert columns.count(column) == 1
    engine.dispose()
