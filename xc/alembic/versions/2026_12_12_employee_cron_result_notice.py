"""Index explicitly enrolled cron result notices; historical rows stay opted out."""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "2026_12_12_cron_result_notice"
down_revision = "2026_12_10_conv_client_msg_id"
branch_labels = None
depends_on = None

TABLE = "agent_task_executions"
INDEX = "ix_agent_task_executions_result_notice"


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if TABLE not in inspector.get_table_names():
        return
    if "result_notice_pending" not in {c["name"] for c in inspector.get_columns(TABLE)}:
        op.add_column(
            TABLE,
            sa.Column(
                "result_notice_pending", sa.Boolean(), nullable=False, server_default=sa.false()
            ),
        )
    if INDEX not in {i["name"] for i in sa.inspect(bind).get_indexes(TABLE)}:
        op.create_index(INDEX, TABLE, ["result_notice_pending", "state", "run_id"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if TABLE not in inspector.get_table_names():
        return
    if INDEX in {i["name"] for i in inspector.get_indexes(TABLE)}:
        op.drop_index(INDEX, table_name=TABLE)
    if "result_notice_pending" in {c["name"] for c in sa.inspect(bind).get_columns(TABLE)}:
        op.drop_column(TABLE, "result_notice_pending")
