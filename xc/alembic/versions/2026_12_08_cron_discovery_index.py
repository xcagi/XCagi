"""Index the job metadata of existing SQL runs for native cron discovery."""

from contextlib import nullcontext

import sqlalchemy as sa

from alembic import op
from app.db.cron_discovery_index import create_index, install, uninstall

revision = "2026_12_08_cron_discovery"
down_revision = "2026_12_08_auth_schema_repair"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    online = bind.dialect.name == "postgresql"
    with op.get_context().autocommit_block() if online else nullcontext():
        if sa.inspect(bind).has_table("agent_runs"):
            install(bind, online=online)
        if sa.inspect(bind).has_table("user_preferences"):
            create_index(bind, "ix_user_preferences_key_owner", "user_preferences",
                         "preference_key, user_id", online=online)


def downgrade():
    bind = op.get_bind()
    bind.exec_driver_sql("DROP INDEX IF EXISTS ix_user_preferences_key_owner")
    uninstall(bind)
