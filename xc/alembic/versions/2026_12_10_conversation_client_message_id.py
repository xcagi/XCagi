"""Add indexed client_message_id column to ai_conversations (#2159)."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "2026_12_10_conv_client_msg_id"
down_revision = "2026_12_09_qms_permissions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "ai_conversations" not in inspector.get_table_names():
        return
    columns = {col["name"] for col in inspector.get_columns("ai_conversations")}
    if "client_message_id" not in columns:
        op.add_column(
            "ai_conversations",
            sa.Column("client_message_id", sa.String(), nullable=True),
        )
    indexes = {idx["name"] for idx in inspector.get_indexes("ai_conversations")}
    if "ix_ai_conversations_client_message_id" not in indexes:
        op.create_index(
            "ix_ai_conversations_client_message_id",
            "ai_conversations",
            ["session_id", "user_id", "client_message_id"],
            unique=False,
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "ai_conversations" not in inspector.get_table_names():
        return
    indexes = {idx["name"] for idx in inspector.get_indexes("ai_conversations")}
    if "ix_ai_conversations_client_message_id" in indexes:
        op.drop_index("ix_ai_conversations_client_message_id", table_name="ai_conversations")
    columns = {col["name"] for col in inspector.get_columns("ai_conversations")}
    if "client_message_id" in columns:
        op.drop_column("ai_conversations", "client_message_id")
