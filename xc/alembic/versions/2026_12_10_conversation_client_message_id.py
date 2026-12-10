"""Add indexed client_message_id column to ai_conversations (#2159)."""

from __future__ import annotations

import json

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
    # Resolve old metadata once, outside message write transactions. An empty
    # string means inspected and absent; NULL remains an old-writer fallback.
    messages = sa.table(
        "ai_conversations",
        sa.column("id", sa.Integer()),
        sa.column("conversation_metadata", sa.Text()),
        sa.column("client_message_id", sa.String()),
    )
    cursor = None
    while True:
        query = sa.select(messages.c.id, messages.c.conversation_metadata).where(
            messages.c.client_message_id.is_(None)
        )
        if cursor is not None:
            query = query.where(messages.c.id > cursor)
        rows = bind.execute(query.order_by(messages.c.id).limit(500)).all()
        if not rows:
            break
        values = []
        for row_id, raw in rows:
            try:
                payload = json.loads(raw or "{}")
            except (TypeError, ValueError):
                payload = {}
            value = payload.get("client_message_id") if isinstance(payload, dict) else None
            values.append(
                {"message_pk": row_id, "client_id": value if isinstance(value, str) else ""}
            )
        bind.execute(
            messages.update()
            .where(messages.c.id == sa.bindparam("message_pk"))
            .values(client_message_id=sa.bindparam("client_id")),
            values,
        )
        cursor = rows[-1][0]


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
