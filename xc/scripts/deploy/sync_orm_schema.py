"""Idempotent additive schema sync for hosts without alembic versioning.

Creates missing tables, adds missing nullable columns, and creates missing
indexes declared by the ORM models. Never drops or alters existing columns.
"""

from __future__ import annotations

from sqlalchemy import inspect, text
from sqlalchemy.schema import CreateColumn


def main() -> int:
    import app.db.models  # noqa: F401  # register every ORM model
    from app.db import engine
    from app.db.db_base import Base

    created_tables: list[str] = []
    added_columns: list[str] = []
    added_indexes: list[str] = []
    skipped: list[str] = []

    with engine.begin() as conn:
        insp = inspect(conn)
        existing = set(insp.get_table_names())

        missing_tables = [
            table for name, table in Base.metadata.tables.items() if name not in existing
        ]
        if missing_tables:
            Base.metadata.create_all(bind=conn, tables=missing_tables, checkfirst=True)
            created_tables = sorted(table.name for table in missing_tables)
            insp = inspect(conn)
            existing |= {table.name for table in missing_tables}

        for name, table in Base.metadata.tables.items():
            if name not in existing:
                continue
            present = {column["name"] for column in insp.get_columns(name)}
            for column in table.columns:
                if column.name in present:
                    continue
                if column.nullable is False and column.server_default is None:
                    skipped.append(f"{name}.{column.name} (NOT NULL without default)")
                    continue
                ddl = (
                    f'ALTER TABLE "{name}" ADD COLUMN IF NOT EXISTS '
                    + str(CreateColumn(column).compile(dialect=conn.dialect))
                )
                conn.execute(text(ddl))
                added_columns.append(f"{name}.{column.name}")

        for name, table in Base.metadata.tables.items():
            if name not in existing:
                continue
            present_indexes = {index["name"] for index in insp.get_indexes(name)}
            for index in table.indexes:
                if index.name in present_indexes:
                    continue
                try:
                    index.create(bind=conn, checkfirst=True)
                except Exception as exc:  # noqa: BLE001
                    skipped.append(f"{name}.{index.name} ({type(exc).__name__})")
                    continue
                added_indexes.append(f"{name}.{index.name}")

    print(
        "schema_sync "
        f"tables_created={len(created_tables)} "
        f"columns_added={len(added_columns)} "
        f"indexes_created={len(added_indexes)} "
        f"skipped={len(skipped)}"
    )
    for item in created_tables:
        print(f"  table: {item}")
    for item in added_columns:
        print(f"  column: {item}")
    for item in added_indexes:
        print(f"  index: {item}")
    for item in skipped:
        print(f"  skipped: {item}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
