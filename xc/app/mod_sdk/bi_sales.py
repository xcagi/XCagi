"""Verified installation, tenant scope and role grants for the BI sales read model."""

from contextlib import contextmanager

from fastapi import HTTPException, Request

from app.application.facades.session_facade import get_auth_service
from app.db.session import get_db
from app.infrastructure.auth.dependencies import get_logged_in_user
from app.infrastructure.tenant_scope import owned_tenant_scope
from app.mod_sdk.runtime_frontend import authorized_install

BI_SALES_API_VERSION = 1


@contextmanager
def sales_workspace(request: Request, *permissions: str):
    _, _, owner = authorized_install(request, "xcagi-bi")
    user = get_logged_in_user(request)
    tenant = getattr(user, "tenant_id", None)
    if type(tenant) is not int or tenant <= 0 or owner != f"tenant:{tenant}":
        raise HTTPException(403, "请使用已绑定本企业的账号查看 BI 报表")
    codes = set(get_auth_service().get_user_permissions(user))
    if "tool.reports.sales_summary" not in codes or not codes.issuperset(permissions):
        raise HTTPException(403, "当前账号缺少此报表操作的权限")
    with owned_tenant_scope(tenant), get_db() as db:
        yield db, tenant, codes
