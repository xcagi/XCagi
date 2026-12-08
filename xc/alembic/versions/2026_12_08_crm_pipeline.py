"""Create the sales CRM pipeline alongside the existing ERP customer and sales tables."""

from alembic import op
from app.db.models.crm_pipeline import (
    CrmContact,
    CrmFollowup,
    CrmLead,
    CrmOpportunity,
    CrmQuoteVersion,
)

revision = "2026_12_08_crm_pipeline"
down_revision = "2026_12_07_shipment_lookup"
branch_labels = None
depends_on = None

_TABLES = (
    CrmContact.__table__,
    CrmLead.__table__,
    CrmOpportunity.__table__,
    CrmFollowup.__table__,
    CrmQuoteVersion.__table__,
)


def upgrade():
    bind = op.get_bind()
    for table in _TABLES:
        table.create(bind, checkfirst=True)


def downgrade():
    bind = op.get_bind()
    for table in reversed(_TABLES):
        table.drop(bind, checkfirst=True)
