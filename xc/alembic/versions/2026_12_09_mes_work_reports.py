"""Add the tenant's production operation report ledger."""

import sqlalchemy as sa

from alembic import op
from app.db.models.mrp import ManufacturingWorkReport
from app.db.models.permission import MES_PERMISSIONS

revision = "2026_12_09_mes_work_reports"
down_revision = "2026_12_08_cron_discovery"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("permissions"):
        raise RuntimeError("permissions table required before MES migration")
    ManufacturingWorkReport.__table__.create(bind, checkfirst=True)
    bind.execute(
        sa.text(
            "INSERT INTO permissions (code, name, module, description) VALUES (:code, :name, 'mes', '') "
            "ON CONFLICT (code) DO NOTHING"
        ),
        [{"code": code, "name": name} for code, name in MES_PERMISSIONS.items()],
    )


def downgrade():
    bind = op.get_bind()
    table = ManufacturingWorkReport.__table__
    if sa.inspect(bind).has_table(table.name):
        if bind.execute(sa.select(table.c.id).limit(1)).first():
            raise RuntimeError("Refusing to erase recorded production work")
        table.drop(bind)
