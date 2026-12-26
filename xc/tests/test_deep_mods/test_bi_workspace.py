"""Exercise the signed BI package with the real Mod installer, RBAC and ERP rows."""

import csv
import io
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db.models import Permission, Role, SalesOrder, User
from app.db.models.user import Session as LoginSession
from app.enterprise.mod_entitlements import request_entitlement_scope, set_session_entitlements
from app.fastapi_routes.mods_routes import get_mods_router
from app.infrastructure.mods import mod_manager
from app.infrastructure.mods.registry import ModRegistry
from app.infrastructure.tenant_scope import owned_tenant_scope

MOD_ID = "xcagi-bi"
SOURCE = Path(__file__).resolve().parents[2] / "mods" / "system" / MOD_ID
PREFIX = f"/api/mod/{MOD_ID}"
PERIOD = {"start_date": "2026-11-01", "end_date": "2026-11-03", "currency": "CNY"}
SUMMARY, DETAIL, EXPORT = "tool.reports.sales_summary", "tool.sales.query", "tool.reports.export"


@pytest.fixture
def workspace(mod_accounts, signed_runtime_mod, monkeypatch):
    monkeypatch.setenv("XCAGI_OWNED_SOURCE_PROFILE", "guarded-host-v1")
    monkeypatch.setenv("XCAGI_REQUIRE_SIGNED_MODS", "1")
    manager = mod_manager.ModManager(str(signed_runtime_mod.root))
    monkeypatch.setattr(mod_manager, "get_mod_manager", lambda: manager)
    monkeypatch.setattr(ModRegistry, "_instance", ModRegistry())
    app = FastAPI()
    app.include_router(get_mods_router())
    with mod_accounts.sessions.begin() as db:
        role = Role(
            name="bi-analyst",
            permissions=[Permission(name=c, code=c) for c in (SUMMARY, DETAIL, EXPORT)],
        )
        db.add(role)
        for uid in (1, 2):
            db.get(User, uid).role = role.name
            db.query(LoginSession).filter_by(user_id=uid).one().entitled_mod_ids_json = json.dumps(
                [MOD_ID]
            )
    for uid, amount in ((1, "142.07"), (2, "999.99")):
        with owned_tenant_scope(uid), mod_accounts.sessions.begin() as db:
            db.add(
                SalesOrder(
                    tenant_id=uid,
                    order_no=f"BI-{uid}",
                    customer_name=f"企业{uid}的客户",
                    confirm_date=date(2026, 11, 2),
                    currency="CNY",
                    state="confirmed",
                    payment_state="partial",
                    total_amount=Decimal(amount),
                    paid_amount=Decimal("10.05"),
                )
            )

    package, _, _ = signed_runtime_mod.build_package(mod_id=MOD_ID, source=SOURCE)
    with TestClient(app) as client:
        assert client.get(PREFIX + "/report", params=PERIOD).status_code == 404
        with request_entitlement_scope():
            set_session_entitlements(
                market_user_id=101, market_username="SUNBIRD", entitled_client_mod_ids={MOD_ID}
            )
            ok, message, _ = manager.install_mod_package(package, owner_scope="tenant:1")
            assert ok, message
            assert mod_manager._register_single_mod_http_routes(app, manager, MOD_ID)
        try:
            yield client
        finally:
            manager.unload_mod(MOD_ID)


def test_tenant_report_drilldown_export_and_uninstall(workspace, mod_accounts):
    client = workspace
    assert client.get(PREFIX + "/report", params=PERIOD).status_code == 401
    client.headers["X-Session-ID"] = "mod-session-2"
    assert client.get(PREFIX + "/report", params=PERIOD).status_code == 403
    client.headers["X-Session-ID"] = "mod-session-1"
    # Extra client-selected tenant fields cannot change the business scope.
    report = client.get(PREFIX + "/report", params={**PERIOD, "tenant_id": 2})
    assert report.status_code == 200, report.text
    assert report.headers["cache-control"] == "no-store"
    data = report.json()
    assert data["kpis"] == {"order_count": 1, "order_amount": "142.07", "paid_amount": "10.05"}
    assert data["can_export"] and data["can_drilldown"]
    assert [r["order_count"] for r in data["trend"]] == [0, 1, 0]
    detail = client.get(PREFIX + "/orders", params={**PERIOD, "payment_state": "partial"}).json()
    assert detail["total"] == 1
    assert (detail["items"][0]["order_no"], detail["items"][0]["order_amount"]) == (
        "BI-1",
        "142.07",
    )
    export = client.get(PREFIX + "/export", params=PERIOD)
    assert export.status_code == 200
    assert "sales-2026-11-01-2026-11-03-CNY.csv" in export.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(export.content.decode("utf-8-sig"))))
    assert rows[1] == [
        "2026-11-01",
        "2026-11-03",
        "CNY",
        "期间合计",
        "全部",
        "1",
        "142.07",
        "10.05",
    ]
    assert rows[-1][3:] == ["当前收款状态", "部分收款", "1", "142.07", "10.05"]
    assert (
        client.get(PREFIX + "/orders", params={**PERIOD, "payment_state": "bad"}).status_code == 422
    )
    assert (
        client.get(PREFIX + "/report", params={**PERIOD, "end_date": "2026-10-31"}).status_code
        == 422
    )
    assert (
        client.get(PREFIX + "/export", params={**PERIOD, "end_date": "2027-12-31"}).status_code
        == 422
    )
    runtime = client.get(f"/api/mods/runtime/{MOD_ID}")
    assert runtime.status_code == 200, runtime.text
    meta = runtime.json()["data"]
    assert meta["routes"][0]["path"] == f"/mod/{MOD_ID}/workspace"
    assert client.get(meta["entry_url"]).status_code == 200
    uninstalled = client.delete(f"/api/mods/{MOD_ID}")
    assert uninstalled.status_code == 200 and uninstalled.json()["success"]
    assert client.get(PREFIX + "/report", params=PERIOD).status_code == 404
    with owned_tenant_scope(1), mod_accounts.sessions() as db:
        assert db.query(SalesOrder).filter_by(
            tenant_id=1, order_no="BI-1"
        ).one().total_amount == Decimal("142.07")


def test_separate_grants_and_account_revocation(workspace, mod_accounts):
    workspace.headers["X-Session-ID"] = "mod-session-1"
    with mod_accounts.sessions.begin() as db:
        role = db.query(Role).filter_by(name="bi-analyst").one()
        role.permissions = [p for p in role.permissions if p.code == SUMMARY]
    data = workspace.get(PREFIX + "/report", params=PERIOD).json()
    assert not data["can_export"] and not data["can_drilldown"]
    assert workspace.get(PREFIX + "/orders", params=PERIOD).status_code == 403
    assert workspace.get(PREFIX + "/export", params=PERIOD).status_code == 403
    with mod_accounts.sessions.begin() as db:
        db.query(LoginSession).filter_by(user_id=1).one().entitled_mod_ids_json = "[]"
    assert workspace.get(PREFIX + "/report", params=PERIOD).status_code == 403
    assert workspace.get(f"/api/mods/runtime/{MOD_ID}").status_code == 403


def test_install_requires_compatible_sales_sdk(monkeypatch):
    from app.infrastructure.mods.manifest import parse_manifest, validate_dependencies
    from app.mod_sdk import bi_sales

    metadata = parse_manifest(str(SOURCE))
    assert validate_dependencies(metadata, [])
    monkeypatch.setattr(bi_sales, "BI_SALES_API_VERSION", 2)
    assert not validate_dependencies(metadata, ["host:bi-sales"])


def test_agent_live_install_query_and_removal(workspace, mod_accounts):
    from app.application.agent_orchestrator.tool_spec import get_tool_action_spec
    from app.application.tools.mod_tool_registry import mod_capability_cards
    from app.application.tools.workflow_tools.dispatch import execute_registered_workflow_tool
    from app.infrastructure.auth.agent_mod_scope import bind_agent_actor_scope

    tid = "mod__xcagi-bi"
    context = {
        "user_id": "1",
        "tenant_id": "1",
        "_actor_authorization": bind_agent_actor_scope(session_id="mod-session-1", user_id="1"),
    }
    assert get_tool_action_spec(tid, "query_report")
    workspace.headers["X-Session-ID"] = "mod-session-1"
    cards = mod_capability_cards(MOD_ID, context)
    assert cards["capability_count"] == 2
    response = workspace.get(f"/api/mods/{MOD_ID}?include_tools=true")
    assert response.json()["data"]["ai_tools"] == cards["tools"], response.text

    def query(**extra):
        return execute_registered_workflow_tool(
            tid, "query_report", {**PERIOD, **extra, "_runtime_context": context}
        )

    result = query()
    assert result["success"], result
    assert result["data"]["kpis"]["order_amount"] == "142.07"
    assert not query(tenant_id=2)["success"]
    with mod_accounts.sessions.begin() as db:
        role = db.query(Role).filter_by(name="bi-analyst").one()
        role.permissions = [
            permission for permission in role.permissions if permission.code != DETAIL
        ]
    assert mod_capability_cards(MOD_ID, context)["capability_count"] == 1
    with mod_accounts.sessions.begin() as db:
        db.query(LoginSession).filter_by(user_id=1).one().entitled_mod_ids_json = "[]"
    assert not mod_capability_cards(MOD_ID, context)["tools"]
    assert not query()["success"]
    workspace.headers["X-Session-ID"] = "mod-session-1"
    assert workspace.delete(f"/api/mods/{MOD_ID}").json()["success"]
    assert not get_tool_action_spec(tid, "query_report")
    assert not query()["success"]
