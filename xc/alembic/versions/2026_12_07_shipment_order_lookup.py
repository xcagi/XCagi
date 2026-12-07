"""Index the original shipment document number while retaining its legacy Text payload."""

import sqlalchemy as sa

from alembic import op
from app.db.shipment_order_lookup import (
    INDEX_NAME,
    backfill_pending_order_numbers,
    install_invalidation,
)

revision = "2026_12_07_shipment_lookup"
down_revision = "2026_12_07_invitation_revoke"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if bind.dialect.name == "sqlite" and not bind.connection.driver_connection.in_transaction:
        # Python's SQLite legacy transaction control does not begin a transaction for DDL.
        bind.exec_driver_sql("BEGIN IMMEDIATE")
    table = "shipment_records"
    inspector = sa.inspect(bind)
    columns = {col["name"]: col for col in inspector.get_columns(table)}
    name = "order_number_digest"
    if name not in columns:
        op.add_column(table, sa.Column(name, sa.String(64), nullable=True))
    elif not (
        isinstance(columns[name]["type"], sa.String)
        and columns[name]["type"].length == 64
        and columns[name]["nullable"]
    ):
        raise RuntimeError("Incompatible shipment order digest column")
    indexes = {i["name"]: i for i in inspector.get_indexes(table)}
    expected = ["tenant_id", name, "id"]
    if INDEX_NAME not in indexes:
        op.create_index(INDEX_NAME, table, expected)
    elif indexes[INDEX_NAME]["column_names"] != expected or indexes[INDEX_NAME]["unique"]:
        raise RuntimeError("Incompatible shipment order lookup index")
    install_invalidation(bind)
    backfill_pending_order_numbers(bind)


def downgrade():
    # Keep the derived column and its invalidation trigger while older writers are active.
    pass
