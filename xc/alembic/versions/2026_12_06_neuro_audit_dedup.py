"""Add durable uniqueness to new consumed-event audit projections."""

import sqlalchemy as sa
from alembic import op

revision = "2026_12_06_neuro_audit_dedup"
down_revision = "2026_12_06_neuro_event_identity"
branch_labels = None
depends_on = None

_TABLE = "neuro_event_log"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(_TABLE):
        raise RuntimeError("neuro_event_log is missing; restore the original schema first")
    columns = {column["name"] for column in inspector.get_columns(_TABLE)}
    if "event_id" not in columns:
        raise RuntimeError("original event identity migration is missing")
    if "audit_key" not in columns:
        op.add_column(_TABLE, sa.Column("audit_key", sa.String(64), nullable=True))
    indexes = {index["name"]: index for index in sa.inspect(op.get_bind()).get_indexes(_TABLE)}
    for name, column, unique in (
        ("ix_neuro_event_log_audit_key", "audit_key", True),
        ("ix_neuro_event_log_event_id", "event_id", False),
    ):
        if name not in indexes:
            op.create_index(name, _TABLE, [column], unique=unique)
        elif indexes[name]["column_names"] != [column] or bool(indexes[name]["unique"]) != unique:
            raise RuntimeError("existing event audit index has an incompatible definition")


def downgrade() -> None:
    # Preserve the original identity and uniqueness evidence on rollback.
    pass
