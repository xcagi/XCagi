"""Persist individually revocable owner scopes alongside one-use step receipts."""

import sqlalchemy as sa

from alembic import op

revision = "2026_12_06_owner_scope"
down_revision = "2026_11_26_merge_frontend"
branch_labels = None
depends_on = None


def upgrade():
    if sa.inspect(op.get_bind()).has_table("agent_owner_approval_scopes"):
        return
    op.create_table(
        "agent_owner_approval_scopes",
        sa.Column("scope_id", sa.String(32), primary_key=True),
        sa.Column("owner_id", sa.String(96), nullable=False),
        sa.Column("tenant_id", sa.String(96), nullable=False),
        sa.Column("binding", sa.String(64), nullable=False),
        sa.Column("steps_sha256", sa.String(64), nullable=False),
        sa.Column("run_id", sa.String(96), nullable=True),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("expires_at", sa.Integer, nullable=False),
        sa.Column("consumed", sa.Integer, nullable=False),
    )


def downgrade():
    op.drop_table("agent_owner_approval_scopes")
