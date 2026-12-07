"""Bind an approved enterprise solution and its invitation to the original lead."""

import sqlalchemy as sa

from alembic import op

revision = "20261207_enterprise_solutions"
down_revision = "20261130_membership_contracts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "enterprise_solutions" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "enterprise_solutions",
        sa.Column(
            "landing_contact_id",
            sa.Integer(),
            sa.ForeignKey("landing_contact_submissions.id"),
            primary_key=True,
        ),
        sa.Column("work_order_no", sa.String(32), unique=True, nullable=False),
        sa.Column(
            "market_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False
        ),
        sa.Column("enterprise_subject_id", sa.String(128), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("delivery_scope", sa.Text(), nullable=False),
        sa.Column("reception_evidence", sa.Text(), nullable=False),
        sa.Column("approval_digest", sa.String(64), nullable=False),
        sa.Column(
            "approved_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=False
        ),
        sa.Column("approved_at", sa.DateTime(), nullable=False),
        sa.Column("authorized_by", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("authorized_at", sa.DateTime()),
        sa.Column("accepted_at", sa.DateTime()),
        sa.Column("code_hash", sa.String(64), unique=True),
        sa.Column("expires_at", sa.DateTime()),
        sa.Column("revoked_at", sa.DateTime()),
        sa.Column("revoked_by", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("redeemed_at", sa.DateTime()),
        sa.Column("workspace_life_id", sa.String(36)),
    )
    op.create_index(
        "ix_enterprise_solutions_market_user_id",
        "enterprise_solutions",
        ["market_user_id"],
    )


def downgrade() -> None:
    raise RuntimeError(
        "downgrade would remove recorded customer confirmations and redemptions"
    )
