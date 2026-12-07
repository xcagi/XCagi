"""Persist owner revocation of unredeemed tenant invitations."""

from alembic import op
from app.db.tenant_rbac_bootstrap import ensure_invitation_revocation_column

revision = "2026_12_07_invitation_revoke"
down_revision = "2026_12_07_service_ticket_owner"
branch_labels = None
depends_on = None


def upgrade():
    ensure_invitation_revocation_column(op.get_bind())


def downgrade():
    # Preserve revocation history on rollback. Older versions enforce expires_at.
    pass
