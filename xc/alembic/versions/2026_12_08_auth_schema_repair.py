"""Repair login columns in already-stamped databases via the owning migrations."""

import sqlalchemy as sa
from alembic.script import ScriptDirectory

from alembic import op

revision = "2026_12_08_auth_schema_repair"
down_revision = "2026_12_08_crm_pipeline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table("sessions"):
        raise RuntimeError("Login schema repair requires the original sessions table")
    scripts = ScriptDirectory.from_config(op.get_context().config)
    for owner in ("2026_11_24_account_license", "2026_11_24_trial_session"):
        migration = scripts.get_revision(owner)
        if migration is None:
            raise RuntimeError(f"Missing login schema revision {owner}")
        migration.module.upgrade()


def downgrade() -> None:
    # Both fields on users and the session deadline belong to earlier revisions.
    pass
