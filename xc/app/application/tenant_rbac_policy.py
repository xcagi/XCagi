"""Tenant role capabilities are a deliberately small subset of host permissions."""

from __future__ import annotations

from app.db.models.permission import MES_PERMISSIONS
from app.db.models.tenant import Tenant
from app.db.models.user import User
from app.db.session import get_host_db

# These API families enforce the authenticated user id on every resource and
# tenant scope on writes. Other legacy business permissions are not grantable
# until their route-level authorization has the same guarantee.
TENANT_PERMISSION_CODES = frozenset(
    {
        *MES_PERMISSIONS,
        "tenant.manage_roles",
        "scm.plan.view",
        "tool.purchase.query_orders",
        "tool.purchase.create_order",
        "model_payment.refund",
        "elt.read",
        "elt.template.manage",
        "elt.execute",
        "elt.rollback",
        "elt.target.manage",
        "project.view",
        "project.edit",
        "customer.view",
        "qms.view",
        "qms.edit",
    }
)


def is_tenant_role(role_name: str) -> bool:
    return str(role_name or "").startswith("tenant:")


def role_belongs_to_user(role_name: str, tenant_id: int | None) -> bool:
    if not is_tenant_role(role_name):
        return True
    parts = role_name.split(":", 2)
    return len(parts) == 3 and tenant_id is not None and parts[1] == str(tenant_id)


def owner_permission_for_user(user: User) -> bool:
    owner_id = user.id
    if owner_id is None or not user.tenant_id or not user.market_user_id:
        return False
    with get_host_db() as db:
        return (
            db.query(Tenant.id)
            .filter(
                Tenant.id == int(user.tenant_id),
                Tenant.owner_user_id == owner_id,
                Tenant.is_active.is_(True),
            )
            .first()
            is not None
        )
