from datetime import timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import db as host_db
from app.application import enterprise_login_flow as flow
from app.application.enterprise_solution_handoff import enterprise_solution_plans
from app.application.tenant_rbac_app_service import TenantIdentityError
from app.application.tenant_workspace_prefs import workspace_life_identity
from app.db.models import Tenant, User, UserPreference, UserSession
from app.fastapi_routes import market_account
from app.utils.time import utc_now_naive

CODE = "MXE1-" + "x" * 43
SID = "solution-test-session"


@pytest.fixture
def host(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'desktop.sqlite3'}")
    for model in (User, Tenant, UserSession, UserPreference):
        model.__table__.create(engine)
    factory = sessionmaker(engine)
    monkeypatch.setattr(host_db, "HostSessionLocal", factory)
    monkeypatch.setattr("app.db.session.SessionLocal", factory)
    monkeypatch.setattr("app.application.desktop_admin_gate.is_desktop_runtime", lambda: True)
    monkeypatch.setattr(flow, "_is_desktop_runtime", lambda: True)
    with factory.begin() as db:
        db.add(User(id=2, username="customer", password="unused", tier="enterprise",
                    market_user_id=17, tenant_id=4, account_tier="pro"))
        db.flush()
        db.add(Tenant(id=4, code="factory", owner_user_id=2))
        db.add(UserSession(session_id=SID, user_id=2, tenant_id=4, market_user_id=17,
                           market_access_token="market-test-account", market_is_enterprise=True,
                           expires_at=utc_now_naive() + timedelta(hours=1)))
    yield factory
    engine.dispose()


def market_plan():
    return {"market_user_id": 17, "workspace_life_id": workspace_life_identity(2)["life_id"],
            "work_order_no": "WO-test", "summary": "复核入库验收", "status": "redeemed",
            "delivery_scope": "导入样品，由库管复核。", "pricing_status": "pending_quote"}


@pytest.mark.asyncio
async def test_redeem_then_read_same_plan_in_original_workspace(host, workspace_prefs_app, monkeypatch):
    plan = market_plan()
    market = AsyncMock(side_effect=[{"ok": True, "plan": plan}, {"ok": True, "plans": [plan]}])
    monkeypatch.setattr(market_account, "_proxy_json", market)
    rows = await enterprise_solution_plans(2, SID, invitation=CODE)
    submitted = market.await_args
    assert submitted.args == ("POST", "/api/enterprise-solutions/redeem")
    assert submitted.kwargs["json_body"] == {"code": CODE, "workspace_life_id": plan["workspace_life_id"]}
    assert submitted.kwargs["authorization"] == "market-test-account"
    assert submitted.kwargs["sensitive"] and submitted.kwargs["retries"] == 1
    with TestClient(workspace_prefs_app) as client:
        response = client.get("/api/workspace/enterprise-solutions", headers={"X-Session-ID": SID})
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "private, no-store"
    assert response.json()["plans"] == rows == [{"work_order_no": "WO-test", "summary": "复核入库验收",
                                                "delivery_scope": "导入样品，由库管复核。", "pricing_status": "pending_quote"}]
    assert market.await_args.args == ("GET", "/api/enterprise-solutions/mine?workspace_life_id=" + plan["workspace_life_id"])


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["foreign_account", "other_workspace", "unredeemed", "scope_revoked_in_flight"])
async def test_desktop_refuses_changed_plan_or_scope(host, monkeypatch, change):
    plan = market_plan()

    async def changed_response(*args, **kwargs):
        if change == "foreign_account":
            plan["market_user_id"] = 31
        elif change == "other_workspace":
            plan["workspace_life_id"] = str(uuid4())
        elif change == "unredeemed":
            plan["status"] = "confirmed"
        else:
            with host.begin() as db:
                db.query(UserSession).filter_by(session_id=SID).delete()
        return {"ok": True, "plans": [plan]}

    monkeypatch.setattr(market_account, "_proxy_json", changed_response)
    with pytest.raises(TenantIdentityError):
        await enterprise_solution_plans(2, SID)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["member", "impersonating", "wrong_tenant", "wrong_actor"])
async def test_requires_original_owner_session_before_network(host, monkeypatch, change):
    market = AsyncMock()
    monkeypatch.setattr(market_account, "_proxy_json", market)
    with host.begin() as db:
        row = db.query(UserSession).filter_by(session_id=SID).one()
        if change == "member":
            db.get(Tenant, 4).owner_user_id = None
        elif change == "impersonating":
            row.impersonating_market_user_id = 99
        elif change == "wrong_tenant":
            row.tenant_id = 9
    with pytest.raises(TenantIdentityError):
        await enterprise_solution_plans(8 if change == "wrong_actor" else 2, SID, invitation=CODE)
    market.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("entitled", [True, False])
async def test_enterprise_login_routes_only_verified_new_company_invitation(host, monkeypatch, entitled):
    from fastapi import BackgroundTasks

    from app.application import tenant_subscription_app_service
    from app.application.enterprise_login_finalize import finalize_enterprise_login
    from app.enterprise import mod_entitlements

    market = AsyncMock(return_value={"ok": True, "plan": market_plan()})
    monkeypatch.setattr(market_account, "_proxy_json", market)
    monkeypatch.setattr(mod_entitlements, "refresh_session_entitlements_from_market", AsyncMock(return_value=set()))
    monkeypatch.setattr(mod_entitlements, "reload_enterprise_mods_after_login", AsyncMock())
    monkeypatch.setattr(tenant_subscription_app_service, "apply_paid_plan_for_user", lambda **kw: entitled)
    market_result = {"success": True, "token": "market-test-account", "is_enterprise": True,
                     "account_state": "active", "desktop_access": True, "active_plan_id": "saas-permanent-standard",
                     "raw": {"user": {"id": 17, "username": "customer", "company": "customer"}}}
    result = await finalize_enterprise_login(
        result={"success": True, "user": {"id": 2}}, session_id=SID, market_result=market_result,
        account_kind="enterprise", username="customer", sku="enterprise", invitation_code=CODE,
        background_tasks=BackgroundTasks()
    )
    assert result["success"] is entitled
    assert CODE not in str(result)
    if entitled:
        assert result["enterprise_solution_work_order"] == "WO-test"
        assert market.await_args.args == ("POST", "/api/enterprise-solutions/redeem")
    else:
        market.assert_not_called()
