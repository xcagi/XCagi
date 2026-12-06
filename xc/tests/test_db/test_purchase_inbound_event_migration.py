"""Existing receipts keep their original meaning across event-outbox provisioning."""

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.exc import IntegrityError


def test_purchase_event_migration_preserves_legacy_rows_and_enforces_identity(tmp_path):
    path = (
        Path(__file__).resolve().parents[2]
        / "alembic/versions/2026_12_06_purchase_event_receipt.py"
    )
    spec = spec_from_file_location("purchase_event_migration", path)
    migration = module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    try:
        with engine.begin() as db:
            db.exec_driver_sql("PRAGMA foreign_keys=ON")
            db.exec_driver_sql("CREATE TABLE purchase_inbounds (id INTEGER PRIMARY KEY)")
            db.exec_driver_sql("INSERT INTO purchase_inbounds VALUES (41)")
            migration.op = Operations(MigrationContext.configure(db))
            migration.upgrade()
            migration.upgrade()
            assert db.exec_driver_sql("SELECT id FROM purchase_inbounds").scalars().all() == [41]
            assert db.exec_driver_sql("SELECT count(*) FROM purchase_inbound_events").scalar() == 0
            ins = (
                "INSERT INTO purchase_inbound_events "
                "(event_id, inbound_id, tenant_id, event_type, envelope, state) "
                "VALUES (?, ?, ?, 'inventory.inbound_created', '{}', 'pending')"
            )
            db.exec_driver_sql(ins, ("evt-41", 41, 1))
            for params in [("evt-41", 41, 1), ("evt-missing", 404, 1), ("evt-tenant", 41, None)]:
                with pytest.raises(IntegrityError), db.begin_nested():
                    db.exec_driver_sql(ins, params)
            migration.downgrade()
            assert (
                db.exec_driver_sql("SELECT event_id FROM purchase_inbound_events").scalar()
                == "evt-41"
            )
    finally:
        engine.dispose()
