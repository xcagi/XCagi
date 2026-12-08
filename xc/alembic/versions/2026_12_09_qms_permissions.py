"""Provide QMS permission codes on existing hosts and grant the built-in admin role."""

import sqlalchemy as sa

from alembic import op

revision = "2026_12_09_qms_permissions"
down_revision = "2026_12_09_mes_work_reports"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    for code, name in (("qms.view", "查看质量检验"), ("qms.edit", "办理质量检验与整改")):
        bind.execute(
            sa.text(
                "INSERT INTO permissions (name, code, module, description) "
                "VALUES (:name, :code, 'qms', '') ON CONFLICT (code) DO NOTHING"
            ),
            {"name": name, "code": code},
        )
    bind.execute(
        sa.text(
            "INSERT INTO role_permissions (role_id, permission_id) "
            "SELECT r.id, p.id FROM roles r CROSS JOIN permissions p "
            "WHERE r.name = 'admin' AND r.is_system = TRUE AND p.code IN ('qms.view', 'qms.edit') "
            "ON CONFLICT (role_id, permission_id) DO NOTHING"
        )
    )


def downgrade() -> None:
    # Existing or subsequently assigned grants have no provenance; preserve them.
    pass
