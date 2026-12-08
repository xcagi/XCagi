"""Schema drift is blocked without executing DDL in the startup gate."""

from pathlib import Path

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text

from app.db.bootstrap.mobile_push_schema import require_mobile_push_schema
from app.db.models.mobile_device import MobileDeviceToken


def test_mobile_push_schema_rejects_unmigrated_database_and_recovers(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy_push.db'}")
    with engine.begin() as conn:
        conn.exec_driver_sql(
            """CREATE TABLE mobile_device_tokens (
                id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, fcm_token TEXT NOT NULL,
                push_provider VARCHAR(16), push_token TEXT, product_sku VARCHAR(32),
                platform VARCHAR(32), device_label VARCHAR(200), updated_at DATETIME
            )"""
        )
        conn.execute(text("INSERT INTO mobile_device_tokens (id,user_id,fcm_token) VALUES (1,7,'old')"))
    with pytest.raises(RuntimeError, match=r"missing column mobile_device_tokens.binding_hash"):
        require_mobile_push_schema(engine)
    assert "binding_hash" not in {item["name"] for item in inspect(engine).get_columns("mobile_device_tokens")}
    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    scripts = ScriptDirectory.from_config(config)
    revision = scripts.get_revision("2026_12_08_push_binding")
    assert revision is not None
    for _ in range(2):
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            revision.module.upgrade()
        require_mobile_push_schema(engine)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT id,user_id,fcm_token,binding_hash FROM mobile_device_tokens")).one() == (1,7,"old",None)


def test_mobile_push_schema_rejects_missing_table_and_incorrect_index(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'index.db'}")
    with pytest.raises(RuntimeError, match="missing table mobile_device_tokens"):
        require_mobile_push_schema(engine)
    assert not inspect(engine).has_table("mobile_device_tokens")
    MobileDeviceToken.__table__.create(engine)
    require_mobile_push_schema(engine)
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP INDEX uq_mobile_push_binding_hash")
        conn.exec_driver_sql(
            "CREATE INDEX uq_mobile_push_binding_hash ON mobile_device_tokens(binding_hash)"
        )
    with pytest.raises(RuntimeError, match="invalid unique index uq_mobile_push_binding_hash"):
        require_mobile_push_schema(engine)
    assert not next(
        item for item in inspect(engine).get_indexes("mobile_device_tokens")
        if item["name"] == "uq_mobile_push_binding_hash"
    )["unique"]
