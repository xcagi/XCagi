"""Existing event projection upgrades without fabricating or deleting history."""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations


def test_existing_event_projection_upgrade_preserves_rows(tmp_path):
    path = (
        Path(__file__).resolve().parents[2]
        / "alembic/versions/2026_12_06_neuro_event_identity.py"
    )
    spec = spec_from_file_location("neuro_identity_migration", path)
    assert spec is not None and spec.loader is not None
    migration = module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'legacy-neuro.sqlite'}")
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "CREATE TABLE neuro_event_log (id INTEGER PRIMARY KEY, correlation_id VARCHAR(64))"
            )
            conn.exec_driver_sql("INSERT INTO neuro_event_log VALUES (1, 'legacy-reference')")
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                migration.upgrade()
                migration.downgrade()
            columns = {column["name"] for column in sa.inspect(conn).get_columns("neuro_event_log")}
            assert set(migration._FIELDS) <= columns
            row = conn.exec_driver_sql("SELECT * FROM neuro_event_log").mappings().one()
            assert row["correlation_id"] == "legacy-reference"
            assert all(row[name] is None for name in migration._FIELDS)
    finally:
        engine.dispose()
