"""Register SCM read access and the existing purchase executor grants on upgrades."""

import sqlalchemy as sa

from alembic import op

revision = "2026_12_09_scm_plan_rbac"
down_revision = "2026_12_09_mes_work_reports"
branch_labels = None
depends_on = None

PERMISSIONS = (
    ("scm.plan.view", "查看供应链补货计划", "scm"),
    ("tool.purchase.query_orders", "查看采购订单", "purchase"),
    ("tool.purchase.create_order", "创建采购订单", "purchase"),
)


def upgrade():
    bind = op.get_bind()
    for code, name, module in PERMISSIONS:
        bind.execute(
            sa.text(
                "INSERT INTO permissions (name, code, module, description) "
                "SELECT :name, CAST(:code AS VARCHAR), :module, '' "
                "WHERE NOT EXISTS (SELECT 1 FROM permissions WHERE code = :code)"
            ),
            {"name": name, "code": code, "module": module},
        )
    # The application checks the session's installed SCM entitlement separately.
    # ERP execution remains an opt-in grant on every tenant role.
    bind.execute(
        sa.text(
            "INSERT INTO role_permissions (role_id, permission_id) "
            "SELECT r.id, p.id FROM roles r CROSS JOIN permissions p "
            "WHERE r.is_system AND r.name = 'admin' AND p.code = 'scm.plan.view' "
            "AND NOT EXISTS (SELECT 1 FROM role_permissions rp "
            "WHERE rp.role_id = r.id AND rp.permission_id = p.id)"
        )
    )


def downgrade():
    # Existing or subsequently assigned ERP grants have no migration provenance.
    pass
