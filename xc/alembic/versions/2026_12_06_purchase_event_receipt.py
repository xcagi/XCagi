"""Retain envelopes alongside newly committed purchase receipts."""

import sqlalchemy as sa

from alembic import op

revision = "2026_12_06_purchase_evt"
down_revision = "2026_12_06_neuro_audit_dedup"
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    table = "purchase_inbound_events"
    if not inspector.has_table("purchase_inbounds"):
        raise RuntimeError("purchase_inbounds is missing")
    if not inspector.has_table(table):
        op.create_table(
            table,
            sa.Column("event_id", sa.String(64), primary_key=True),
            sa.Column(
                "inbound_id", sa.Integer, sa.ForeignKey("purchase_inbounds.id"), nullable=False
            ),
            sa.Column("tenant_id", sa.Integer, nullable=True),
            sa.Column("event_type", sa.String(100), nullable=False),
            sa.Column("envelope", sa.Text, nullable=False),
            sa.Column("state", sa.String(20), nullable=False),
            sa.CheckConstraint(
                "tenant_id IS NOT NULL OR state = 'unscoped_review'", name="ck_purchase_event_scope"
            ),
        )
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}
    if columns != {"event_id", "inbound_id", "tenant_id", "event_type", "envelope", "state"}:
        raise RuntimeError("purchase inbound event schema does not match the durable receipt")
    inspector = sa.inspect(op.get_bind())
    if inspector.get_pk_constraint(table)["constrained_columns"] != ["event_id"]:
        raise RuntimeError("purchase inbound event identity must be unique")
    if any(
        c["nullable"]
        for c in inspector.get_columns(table)
        if c["name"] not in ("event_id", "tenant_id")
    ):
        raise RuntimeError("incomplete purchase inbound event schema")
    if not any(
        fk["constrained_columns"] == ["inbound_id"]
        and fk["referred_table"] == "purchase_inbounds"
        and fk["referred_columns"] == ["id"]
        for fk in inspector.get_foreign_keys(table)
    ):
        raise RuntimeError("purchase inbound event has no original receipt")
    indexes = {index["name"]: index for index in inspector.get_indexes(table)}
    for name, keys in (
        ("ix_purchase_event_recovery", ["event_type", "state", "event_id"]),
        ("ix_purchase_inbound_events_tenant_id", ["tenant_id"]),
    ):
        if name not in indexes:
            op.create_index(name, table, keys)
        elif indexes[name]["column_names"] != keys:
            raise RuntimeError("incompatible purchase event index")


def downgrade():
    # Delivery attempts and uncertain outcomes are retained on rollback.
    pass
