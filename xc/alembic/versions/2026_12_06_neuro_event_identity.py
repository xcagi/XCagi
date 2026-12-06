"""Preserve event envelope identity in the existing consumed-event projection."""
import sqlalchemy as sa
from alembic import op

revision = "2026_12_06_neuro_event_identity"
down_revision = "2026_11_26_merge_frontend"
branch_labels = None
depends_on = None

_TABLE = "neuro_event_log"
_FIELDS = ("event_id", "causation_id", "trace_id", "span_id", "parent_span_id")


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(_TABLE):
        raise RuntimeError("neuro_event_log is missing; restore the original schema first")
    columns = {column["name"] for column in inspector.get_columns(_TABLE)}
    for name in _FIELDS:
        if name not in columns:
            op.add_column(_TABLE, sa.Column(name, sa.Text(), nullable=True))


def downgrade() -> None:
    # Retain historical audit identity on rollback. Older ORM mappings ignore
    # the additive nullable columns; deleting them would destroy evidence.
    pass
