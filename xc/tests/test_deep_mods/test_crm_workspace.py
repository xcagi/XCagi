"""Signed CRM installation through the HTTP adapter and the independently loaded UI."""

import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db.models import Permission, Role, User
from app.db.models.user import Session as LoginSession
from app.fastapi_routes.mod_runtime_frontend import router as runtime_router
from app.infrastructure.mods.install_receipts import mark_runtime_loaded
from app.mod_sdk.mods_bus import import_mod_backend_py
from tests.test_application.test_external_mcp_access import clean_operator_env as clean_operator_env
from tests.test_deep_mods.runtime_browser import run_signed_workspace_in_chromium

MOD = "xcagi-crm"
PREFIX = f"/api/mod/{MOD}"
XC = Path(__file__).resolve().parents[2]


@pytest.fixture
def workspace(mod_accounts, signed_runtime_mod, monkeypatch):
    monkeypatch.setenv("XCAGI_OWNED_SOURCE_PROFILE", "guarded-host-v1")
    return _install_workspace(mod_accounts, signed_runtime_mod, monkeypatch)


def _install_workspace(mod_accounts, signed_runtime_mod, monkeypatch):
    # The fixture provides an actual account database. Use its path for the normal
    # Mod-aware business session, including the existing ERP customer repository.
    import app.db as database
    import app.db.session as sessions

    monkeypatch.setenv("DATABASE_URL", str(mod_accounts.engine.url))
    monkeypatch.setattr(sessions, "SessionLocal", database.SessionLocal)
    with mod_accounts.sessions.begin() as db:
        role = Role(
            name="crm-sales",
            permissions=[
                Permission(name=p, code=p)
                for p in ("customer.view", "customer.edit", "tool.sales.create_order")
            ],
        )
        db.add(role)
        for uid in (1, 2):
            db.get(User, uid).role = role.name
            db.query(LoginSession).filter_by(
                session_id=f"mod-session-{uid}"
            ).one().entitled_mod_ids_json = json.dumps([MOD])
    source = signed_runtime_mod.install(mod_id=MOD, source=XC / "mods" / "system" / MOD, owner="")
    mark_runtime_loaded(MOD, mods_root=str(signed_runtime_mod.root), api_registered=True)
    entry = import_mod_backend_py(str(source), MOD, "blueprints")
    app = FastAPI()

    # Match the host middleware's active Mod selection without starting unrelated
    # market synchronization, LLM or desktop services inside the test harness.
    @app.middleware("http")
    async def active_context(request, call_next):
        from app.request_active_mod_ctx import (
            reset_request_active_mod_id,
            set_request_active_mod_id,
        )

        active = request.headers.get("X-XCAGI-Active-Mod-Id")
        token = set_request_active_mod_id(active or MOD)
        try:
            return await call_next(request)
        finally:
            reset_request_active_mod_id(token)

    entry.register_fastapi_routes(app, MOD)
    app.include_router(runtime_router, prefix="/api/mods")
    return app


def test_ownership_receipt_and_rbac(workspace, mod_accounts, signed_runtime_mod):
    with TestClient(workspace) as client:
        assert client.get(PREFIX + "/summary").status_code == 401
        client.cookies.set("session_id", "mod-session-1")
        result = client.post(PREFIX + "/leads", json={"name": "一号线索", "tenant_id": 2})
        assert result.status_code == 200, result.text
        identity = result.json()["data"]["id"]
        client.cookies.set("session_id", "mod-session-2")
        # A client-selected active module cannot grant access to another enterprise.
        client.headers.update({"X-XCAGI-Active-Mod-Id": "xcagi-crm-after-sales"})
        assert client.get(PREFIX + "/leads").json()["total"] == 0
        assert client.post(f"{PREFIX}/leads/{identity}/convert", json={}).status_code == 404
        client.cookies.set("session_id", "mod-session-1")
        with mod_accounts.sessions.begin() as db:
            role = db.query(Role).filter_by(name="crm-sales").one()
            role.permissions = [p for p in role.permissions if p.code == "customer.view"]
        assert client.get(PREFIX + "/summary").json()["permissions"] == {
            "edit": False,
            "quote": False,
        }
        assert client.post(PREFIX + "/leads", json={"name": "no"}).status_code == 403
        (signed_runtime_mod.root / MOD / "frontend" / "runtime" / "index.css").write_text("changed")
        assert client.get(PREFIX + "/summary").status_code == 409
        with mod_accounts.sessions.begin() as db:
            db.query(LoginSession).filter_by(
                session_id="mod-session-1"
            ).one().entitled_mod_ids_json = "[]"
        assert client.get(PREFIX + "/summary").status_code == 403


def test_signed_workspace_in_chromium(workspace, tmp_path):
    run_signed_workspace_in_chromium(
        workspace, tmp_path, MOD, Path(__file__).with_name("crm_workspace_browser.cjs")
    )


def test_won_quote_retry_reports_committed_erp_cancellation(workspace, mod_accounts):
    from app.application.sales_lifecycle_service import SalesLifecycleService
    from app.infrastructure.tenant_scope import owned_tenant_scope

    with TestClient(workspace) as client:
        client.cookies.set("session_id", "mod-session-1")
        lead = client.post(PREFIX + "/leads", json={"name": "确认后取消"}).json()["data"]
        converted = client.post(f"{PREFIX}/leads/{lead['id']}/convert", json={}).json()["data"]
        path = f"{PREFIX}/opportunities/{converted['opportunity']['id']}"
        response = client.post(
            path + "/quote",
            json={"items": [{"product_name": "样品", "quantity": 2, "unit_price": 20}]},
        )
        assert response.status_code == 200, response.text
        quote = response.json()["data"]["quote"]
        order_id = quote["id"]
        binding = {"order_id": order_id, "quote_digest": quote["quote_digest"]}
        confirm = path + "/quotes/1/confirm"
        assert client.post(confirm, json={}).status_code == 409
        assert client.post(confirm, json=dict(binding, order_id=order_id + 1)).status_code == 409
        assert client.post(confirm, json=dict(binding, quote_digest="0" * 64)).status_code == 409
        for _ in range(2):
            response = client.post(confirm, json=binding)
            assert response.status_code == 200 and response.json()["success"] is True
            assert response.json()["data"]["quote"]["state"] == "confirmed"
        with owned_tenant_scope(1), mod_accounts.sessions.begin() as db:
            SalesLifecycleService(db, tenant_id=1).cancel(order_id)
        client.cookies.set("session_id", "mod-session-2")
        hidden = client.post(confirm, json=binding)
        assert hidden.status_code == 404
        client.cookies.set("session_id", "mod-session-1")
        response = client.post(confirm, json=binding)
        assert response.status_code == 409 and response.json().get("success") is not True
        assert response.json()["detail"] == {
            "message": "已保留历史成交记录，关联销售单当前未确认，请核对原订单",
            "code": "crm_quote_confirmation_conflict",
            "opportunity_stage": "won",
            "order_id": order_id,
            "order_state": "cancel",
            "quote_version": 1,
        }
        receipt = client.get(path + "/quote").json()["data"]
        assert receipt["state"] == "cancel" and receipt["confirm_date"] and receipt["cancel_date"]
        assert client.get(PREFIX + "/summary").json()["data"]["won_opportunities"] == 1


def test_industry_inquiries_from_verified_reads(
    signed_runtime_mod, mod_accounts, monkeypatch, tmp_path, clean_operator_env, request
):
    """Only the remote catalog and wire result are synthetic. Exercise SQL tasks and the CRM Mod."""
    from types import SimpleNamespace

    from app.application.agent_orchestrator import run_repository
    from app.application.desktop_admin_gate import local_admin_request
    from app.application.tools.mcp import input_grants, registry
    from app.application.tools.mcp.external_access import (
        execute_external_mcp,
        valid_directory_observation,
    )
    from app.infrastructure.auth.agent_mod_scope import bind_agent_actor_scope
    from app.infrastructure.mcp.client import McpToolInfo
    from tests.test_application.test_external_mcp_access import _operator_env
    from tests.test_application.test_xiaox_tools import _action_args, _execute, _make_bridge

    workspace = _install_workspace(mod_accounts, signed_runtime_mod, monkeypatch)
    monkeypatch.setattr("app.node_role.company_platform_host", lambda: False)
    monkeypatch.setattr("app.node_role.passive_node_enabled", lambda: False)
    monkeypatch.setattr("app.application.desktop_admin_gate.is_desktop_runtime", lambda: True)
    with mod_accounts.sessions.begin() as db:
        db.get(User, 1).tier = "admin"
        row = db.query(LoginSession).filter_by(session_id="mod-session-1").one()
        row.account_kind, row.market_is_admin = "admin", True
    ctx = {
        "user_id": "1",
        "actor_id": "1",
        "tenant_id": 1,
        "_local_admin_request": True,
        "_actor_authorization": bind_agent_actor_scope(session_id="mod-session-1", user_id="1"),
    }
    actor = SimpleNamespace(context=ctx, factory=mod_accounts.sessions, user_id=1, tenant_id=1)
    base = {
        "url": "https://fair.invalid/mcp",
        "transport": "http",
        "keywords": ["光学"],
        "read_only_tools": ["inquiry"],
        "lead_read_tools": ["inquiry"],
    }
    sources = {
        "fair": base,
        "guide": dict(base, documentation_only=True),
        "expo": base,
        "pending": base,
        "directory": dict(base, lead_read_tools=[]),
        "other": dict(base, keywords=["仓储"]),
    }
    _operator_env(monkeypatch, tmp_path, sources)
    owner = input_grants.live_input_owner(ctx)
    with mod_accounts.sessions.begin() as db:
        for name in ("fair", "guide", "expo", "directory"):
            input_grants.write_grant(
                db,
                owner,
                expected_revision=0,
                active=True,
                employee_id="",
                preset="mcp-server:" + name,
            )
    schema = {
        "type": "object",
        "properties": {"industry": {"type": "string"}, "ref": {"type": "string"}},
        "required": ["industry", "ref"],
        "additionalProperties": False,
    }
    monkeypatch.setattr(
        registry, "list_tools", lambda cfg: [McpToolInfo("inquiry", "读取询盘", schema, True)]
    )
    data = {
        "industry": "光学",
        "company": "虚构光谱 A 厂",
        "record_id": "RFQ-7",
        "request": "申请光栅样品报价",
        "event": "quotation",
        "inquiry_ref": "SPEC-7",
        "contact_requested": True,
    }
    calls = []

    def offline_call(config, action, arguments, **kw):
        assert action == "inquiry" and arguments["industry"] == "光学"
        calls.append(arguments["ref"])
        return {
            "success": True,
            "tool": action,
            "server": config.name,
            "structured_content": dict(data),
            "structuredContent": dict(data),
            "content": "fixture",
        }

    monkeypatch.setattr(registry, "call_tool", offline_call)
    task = _make_bridge(
        lambda **kw: actor,
        monkeypatch,
        tmp_path,
        kind="read",
        direct=True,
        customer_names=(),
        message="核对光学行业询盘",
    )
    repo = task.store.repository
    monkeypatch.setattr(run_repository, "_agent_run_repository", repo)
    listing = execute_external_mcp("list", {"query": "光学"}, ctx)["data"]
    levels = {
        s["service_id"]: s["access_level"]
        for s in listing["services"]
        if s["service_id"] in listing["matched_service_ids"]
    }
    assert levels == {
        "mcp-server:fair": "authorized_read_only",
        "mcp-server:guide": "documentation_only",
        "mcp-server:expo": "authorized_read_only",
        "mcp-server:pending": "unavailable",
        "mcp-server:directory": "authorized_read_only",
    }
    assert not calls and not any(s["customer_contact_authorized"] for s in listing["services"])
    assert valid_directory_observation({"query": "光学"}, listing)
    listing["services"][0]["customer_contact_authorized"] = True
    assert not valid_directory_observation({"query": "光学"}, listing)
    path = PREFIX + "/lead-screenings"

    def observe(key, source="fair"):
        _execute(
            task,
            _action_args(
                "mcp__" + source, "inquiry", {"industry": "光学", "ref": key}, call_id=key
            ),
        )
        call = repo.get(task.run.run_id).metadata["xiaox_runtime"]["calls"][key]
        assert call["state"] == "completed" and call["receipt"]["success"], call["receipt"]
        return {"industry": "光学", "source_run_id": task.run.run_id, "source_call_id": key}

    token = local_admin_request.set(True)
    request.addfinalizer(lambda: local_admin_request.reset(token))
    with TestClient(workspace) as client:
        client.cookies.set("session_id", "mod-session-1")
        assert client.post(path, params=observe("docs", "guide")).status_code == 403
        assert client.post(path, params=observe("not-opted-in", "directory")).status_code == 403
        data["event"] = "unverified"
        assert client.post(path, params=observe("unknown")).status_code == 409
        data["event"] = "quotation"
        params = observe("quote")
        assert client.post(path, params=dict(params, industry="仓储")).status_code == 403
        assert client.post(path, params=dict(params, source_call_id="missing")).status_code == 409
        client.cookies.set("session_id", "mod-session-2")
        assert client.post(path, params=params).status_code == 403
        client.cookies.set("session_id", "mod-session-1")
        # Independently changing the stored child invalidates its originating receipt.
        original = repo.get
        child_id = original(task.run.run_id).metadata["xiaox_runtime"]["calls"]["quote"][
            "child_run_id"
        ]

        def stale_child(run_id):
            run = original(run_id)
            if run_id == child_id:
                run.updated_at = "2001-01-01T00:00:00+00:00"
            return run

        with monkeypatch.context() as stale:
            stale.setattr(repo, "get", stale_child)
            assert client.post(path, params=params).status_code == 409
        assert client.get(PREFIX + "/leads").json()["total"] == 0
        response = client.post(path, params=params)
        assert response.status_code == 200, response.text
        first = response.json()["data"]
        assert (
            first["intent"] == "high"
            and first["contact_requested"]
            and not first["customer_contact_authorized"]
        )
        assert first["service_id"] == "mcp-server:fair" and first["record_id"] == "RFQ-7"
        assert client.post(path, params=params).json()["data"] == first
        assert client.get(path + "/" + first["id"]).json()["data"] == first
        with monkeypatch.context() as stale:
            stale.setattr(repo, "get", stale_child)
            assert client.get(path + "/" + first["id"]).status_code == 409
        assert (
            client.get(PREFIX + f"/opportunities/{first['opportunity_id']}").json()["data"][
                "lead_id"
            ]
            == first["lead_id"]
        )
        data.update(company="虚构光谱　Ａ 厂", request="不同需求")
        assert client.post(path, params=observe("ref-conflict", "expo")).status_code == 409
        data["request"] = "申请光栅样品报价"
        duplicate = client.post(path, params=observe("duplicate", "expo")).json()["data"]
        assert (
            duplicate["opportunity_id"] == first["opportunity_id"]
            and duplicate["service_id"] == "mcp-server:expo"
        )
        data["company"] = "另一家虚构企业"
        assert client.post(path, params=observe("conflict")).status_code == 409
        data.update(record_id="declined", do_not_contact=True)
        assert client.post(path, params=observe("refused")).status_code == 409
        for key, level in (("information", "low"), ("demo", "medium")):
            data.update(
                event=key,
                record_id=key,
                request=key,
                do_not_contact=False,
                contact_requested=False,
                inquiry_ref=None,
            )
            item = client.post(path, params=observe(key)).json()["data"]
            assert item["intent"] == level and item["opportunity_id"] is None
        assert client.get(PREFIX + "/leads").json()["total"] == 3
        assert client.get(PREFIX + "/opportunities").json()["total"] == 1
        assert client.get(PREFIX + "/followups").json()["total"] == 4
        manual = client.post(PREFIX + f"/leads/{item['lead_id']}/convert", json={}).json()["data"]
        current = client.get(path + "/" + item["id"]).json()["data"]
        assert (
            current["opportunity_id"] == manual["opportunity"]["id"]
            and current["intent"] == "medium"
        )
        client.cookies.set("session_id", "mod-session-2")
        assert client.get(path + "/" + first["id"]).status_code == 404
        client.cookies.set("session_id", "mod-session-1")
        with mod_accounts.sessions.begin() as db:
            input_grants.write_grant(
                db,
                owner,
                expected_revision=1,
                active=False,
                employee_id="",
                preset="mcp-server:fair",
            )
        assert client.post(path, params=params).status_code == 403
        assert calls == [
            "docs",
            "not-opted-in",
            "unknown",
            "quote",
            "ref-conflict",
            "duplicate",
            "conflict",
            "refused",
            "information",
            "demo",
        ]
