"""Session and transaction contract for the CRM Mod and its extensions."""

from contextlib import contextmanager

from fastapi import HTTPException, Request

from app.application.crm_core import CrmCore, CrmError
from app.application.crm_core.inputs import record_id, text_field
from app.application.crm_core.screening import read_screening as _read_screening, screen_lead
from app.application.customer_app_service import get_customer_app_service
from app.application.facades.session_facade import get_auth_service
from app.db.session import get_db
from app.enterprise.private_delivery_binding import load_session_private_delivery_binding
from app.infrastructure.auth.dependencies import get_logged_in_user, session_id_from_request
from app.infrastructure.tenant_scope import owned_tenant_scope
from app.mod_sdk.runtime_frontend import authorized_install

CRM_WORKSPACE_API_VERSION = 1
CRM_LEAD_SCREENING_API_VERSION = 1

__all__ = [
    "CRM_WORKSPACE_API_VERSION",
    "CRM_LEAD_SCREENING_API_VERSION",
    "CrmCore",
    "CrmError",
    "actor_access",
    "crm_session",
    "update_customer",
    "read_screening",
    "screen_inquiry",
]


def actor_access(
    request: Request, *permissions: str, addon: str | None = None
) -> tuple[int, set[str]]:
    user = get_logged_in_user(request)
    tenant = getattr(user, "tenant_id", None)
    if type(tenant) is not int or tenant <= 0:
        raise HTTPException(403, "CRM 工作台需要已绑定企业的账号")
    binding = load_session_private_delivery_binding(session_id_from_request(request))
    required_mods = ("xcagi-crm", addon) if addon else ("xcagi-crm",)
    for mod_id in required_mods:
        if not binding.get("market_user_id") or mod_id not in binding["mod_ids"]:
            raise HTTPException(403, "当前账号未开通所需的 CRM 模块")
        authorized_install(request, mod_id)
    codes = set(get_auth_service().get_user_permissions(user))
    if not codes.issuperset(permissions):
        raise HTTPException(403, "当前账号缺少此操作的权限")
    return tenant, codes


@contextmanager
def crm_session(tenant: int):
    """Use the shared business masters and keep scope active through commit."""
    with owned_tenant_scope(tenant), get_db() as db:
        yield db


def _actor(request, crm):
    from app.infrastructure.auth.agent_mod_scope import (
        AgentModAuthorizationError,
        bind_agent_actor_scope,
    )

    try:
        actor = bind_agent_actor_scope(
            session_id=session_id_from_request(request), user_id=str(get_logged_in_user(request).id)
        )
    except AgentModAuthorizationError as exc:
        raise CrmError("无法核验当前询盘访问范围", 403) from exc
    if actor["execution_tenant_id"] != str(crm.tenant_id):
        raise CrmError("无法核验企业范围", 403)
    return actor


def read_screening(request, crm, identity):
    return _read_screening(crm, identity, _actor(request, crm))


def screen_inquiry(request: Request, crm: CrmCore, industry: str, run_id: str, call_id: str):
    return screen_lead(crm, _actor(request, crm), industry, run_id, call_id)


def update_customer(request: Request, identity: int, payload: dict):
    """Route name/contact edits through ERP so its version check and rename propagation run."""
    tenant, _ = actor_access(request, "customer.view", "customer.edit")
    try:
        data = {"expected_version": record_id(payload.get("expected_version"))}
        fields = {
            "customer_name": 255,
            "contact_person": 100,
            "contact_phone": 50,
            "contact_address": 500,
        }
        for key, limit in fields.items():
            if key in payload:
                data[key] = text_field(payload, key, limit, required=key == "customer_name")
        if len(data) == 1:
            raise CrmError("请提供需要修改的字段")
        with crm_session(tenant) as db:
            CrmCore(db, tenant).get_record("customers", identity)
    except CrmError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    with owned_tenant_scope(tenant):
        result = get_customer_app_service().update(identity, data)
    if not result.get("success"):
        status = 503 if result.get("reconciliation_required") else 409
        raise HTTPException(status, result.get("message", "客户更新失败，请刷新后重试"))
    return result
