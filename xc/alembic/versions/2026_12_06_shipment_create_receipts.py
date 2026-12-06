"""Bind new shipment commands to their original tenant and resulting business row."""

import sqlalchemy as sa

from alembic import op

revision = "2026_12_06_shipment_event"
down_revision = "2026_12_06_purchase_evt"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("shipment_records"):
        raise RuntimeError("shipment_records is missing")
    if "creation_event_id" not in {
        c["name"] for c in sa.inspect(bind).get_columns("shipment_records")
    }:
        op.add_column(
            "shipment_records", sa.Column("creation_event_id", sa.String(64), nullable=True)
        )
    name = "shipment_creation_receipts"
    if not sa.inspect(bind).has_table(name):
        op.create_table(
            name,
            sa.Column("event_id", sa.String(64), primary_key=True),
            sa.Column("tenant_id", sa.Integer(), nullable=False),
            sa.Column("input_digest", sa.String(64), nullable=False),
            sa.Column("inputs", sa.Text(), nullable=False),
            sa.Column("shipment_id", sa.Integer(), nullable=True),
            sa.Column("result", sa.Text(), nullable=True),
        )
        op.create_index("ix_shipment_creation_receipts_tenant_id", name, ["tenant_id"])
    inspector = sa.inspect(bind)
    if {c["name"] for c in inspector.get_columns(name)} != {
        "event_id",
        "tenant_id",
        "input_digest",
        "inputs",
        "shipment_id",
        "result",
    } or inspector.get_pk_constraint(name)["constrained_columns"] != ["event_id"]:
        raise RuntimeError("Shipment creation receipt schema is incompatible")


def downgrade():
    # Previously published commands can still arrive following a downgrade.
    pass
