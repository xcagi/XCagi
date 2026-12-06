"""Keep the creating host account on local service tickets across devices."""

import sqlalchemy as sa

from alembic import op

revision = "2026_12_07_service_ticket_owner"
down_revision = "2026_12_06_shipment_event"
branch_labels = None
depends_on = None


def upgrade():
    table = "service_requests"
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(table):
        # Fresh boots use ORM metadata; old stores can have this feature uninitialized.
        from app.db.models.service_request import ServiceRequest

        ServiceRequest.__table__.create(op.get_bind())
        return
    columns = {col["name"]: col for col in inspector.get_columns(table)}
    expected = ["owner_user_id", "owner_tenant_id"]
    for name in expected:
        if name not in columns:
            op.add_column(table, sa.Column(name, sa.Integer(), nullable=True))
        elif not isinstance(columns[name]["type"], sa.Integer) or not columns[name]["nullable"]:
            raise RuntimeError(f"Incompatible service ticket ownership column: {name}")
    indexes = {item["name"]: item["column_names"] for item in inspector.get_indexes(table)}
    key = "ix_service_request_owner"
    if key not in indexes:
        op.create_index(key, table, expected)
    elif indexes[key] != expected:
        raise RuntimeError("Incompatible service ticket owner index")


def downgrade():
    # Keep the account binding if an earlier application build is restored.
    pass
