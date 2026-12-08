"""Read-only startup gate for the existing mobile push binding migration."""

from __future__ import annotations

from sqlalchemy import inspect

from app.db.models.mobile_device import MobileDeviceToken


def require_mobile_push_schema(bind) -> None:
    """Reject an unmigrated host DB before schedulers and business routes start.

    Never create, repair or stamp a table here: production migrations require
    an operator-reviewed backup and the authoritative Alembic chain.
    """
    table = MobileDeviceToken.__table__
    inspector = inspect(bind)
    if not inspector.has_table(table.name, schema=table.schema):
        problems = [f"missing table {table.name}"]
    else:
        columns = {
            item["name"] for item in inspector.get_columns(table.name, schema=table.schema)
        }
        indexes = {
            item["name"]: item for item in inspector.get_indexes(table.name, schema=table.schema)
        }
        problems = [
            f"missing column {table.name}.{name}" for name in sorted(set(table.columns.keys()) - columns)
        ]
        for expected in sorted(table.indexes, key=lambda index: index.name or ""):
            if not expected.unique:
                continue
            actual = indexes.get(expected.name, {})
            options = actual.get("dialect_options") or {}
            if (
                not actual.get("unique")
                or actual.get("column_names") != [column.name for column in expected.columns]
                or options.get("postgresql_where") is not None
                or options.get("sqlite_where") is not None
            ):
                problems.append(f"missing or invalid unique index {expected.name}")
    if problems:
        raise RuntimeError(
            "mobile push schema is not ready; " + "; ".join(problems)
            + ". Operator: verify the target host database, backup, and run the "
            "authoritative Alembic upgrade (2026_12_08_push_binding)."
        )
