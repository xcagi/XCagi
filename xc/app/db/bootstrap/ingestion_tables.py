"""Auxiliary tables used by intent training and extraction logging."""

from sqlalchemy import DDL, text
from sqlalchemy.engine import Engine


def _column_types(engine: Engine) -> dict[str, str]:
    if engine.dialect.name == "sqlite":
        return {"primary_key": "INTEGER PRIMARY KEY AUTOINCREMENT", "confidence": "REAL"}
    return {"primary_key": "BIGSERIAL PRIMARY KEY", "confidence": "DOUBLE PRECISION"}


def init_distillation_tables(engine: Engine) -> None:
    types = _column_types(engine)
    with engine.begin() as conn:
        conn.execute(
            DDL(
                """
            CREATE TABLE IF NOT EXISTS distillation_log (
                id %(primary_key)s, query TEXT NOT NULL, intent TEXT NOT NULL,
                slots TEXT, confidence %(confidence)s DEFAULT 1.0,
                source TEXT DEFAULT 'manual', created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                used_for_training INTEGER DEFAULT 0
            )""",
                context=types,
            )
        )
        conn.execute(
            DDL(
                """
            CREATE TABLE IF NOT EXISTS training_stats (
                id %(primary_key)s, intent TEXT NOT NULL, count INTEGER DEFAULT 0,
                last_updated TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )""",
                context=types,
            )
        )
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_intent ON distillation_log(intent)"))
        conn.execute(
            text("CREATE INDEX IF NOT EXISTS idx_used ON distillation_log(used_for_training)")
        )


def init_extract_logs_tables(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(
            DDL(
                """
            CREATE TABLE IF NOT EXISTS extract_logs (
                id %(primary_key)s, file_name TEXT, file_path TEXT, data_type TEXT,
                total_rows INTEGER DEFAULT 0, valid_rows INTEGER, imported_rows INTEGER,
                skipped_rows INTEGER, failed_rows INTEGER, status TEXT DEFAULT 'pending',
                error_message TEXT, field_mapping TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )""",
                context=_column_types(engine),
            )
        )
