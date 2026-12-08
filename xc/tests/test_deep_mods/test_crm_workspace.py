"""Signed CRM installation through the HTTP adapter and the independently loaded UI."""

import json
import os
import shutil
import socket
import subprocess
import threading
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.responses import HTMLResponse, Response
from fastapi.testclient import TestClient

from app.db.models import Permission, Role, User
from app.db.models.user import Session as LoginSession
from app.fastapi_routes.mod_runtime_frontend import router as runtime_router
from app.infrastructure.mods.install_receipts import mark_runtime_loaded
from app.mod_sdk.mods_bus import import_mod_backend_py

MOD = "xcagi-crm"
PREFIX = f"/api/mod/{MOD}"
XC = Path(__file__).resolve().parents[2]


@pytest.fixture
def workspace(mod_accounts, signed_runtime_mod, monkeypatch):
    # The fixture provides an actual account database. Use its path for the normal
    # Mod-aware business session, including the existing ERP customer repository.
    import app.db as database
    import app.db.session as sessions

    monkeypatch.setenv("DATABASE_URL", str(mod_accounts.engine.url))
    monkeypatch.setattr(sessions, "SessionLocal", database.SessionLocal)
    monkeypatch.setenv("XCAGI_OWNED_SOURCE_PROFILE", "guarded-host-v1")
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
    source = signed_runtime_mod.install(mod_id=MOD, source=XC / "mods" / MOD, owner="")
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
    """Mount the signed JS and use the actual host SDK against a listening API."""
    import uvicorn

    node = shutil.which("node")
    browser = os.environ.get("CHROMIUM_EXECUTABLE_PATH") or shutil.which("chromium")
    frontend = XC / "frontend"
    if not node or not browser or not (frontend / "node_modules/playwright/package.json").exists():
        pytest.skip("Requires frontend npm dependencies and Chromium")
    if subprocess.run([browser, "--version"], capture_output=True).returncode:
        pytest.skip("Chromium launcher has no installed browser executable")
    sdk_file = tmp_path / "host-sdk.js"
    # The shell normally supplies these two account-store values. Keep the
    # actual runtime loader, request scoping, fetch and CSRF implementation.
    account = tmp_path / "account-store.js"
    account.write_text(
        "export const LS_MARKET_USER_JSON = 'crm-browser-test'; "
        "export const getRuntimeTenantStorageScopeInput = () => ({tenantId: 1});"
    )
    subprocess.run(
        [
            str(frontend / "node_modules/.bin/esbuild"),
            "src/utils/runtimeModSdk.ts",
            "--bundle",
            "--format=esm",
            "--define:import.meta.env={}",
            "--alias:@=./src",
            f"--alias:@/api/marketAccount={account}",
            f"--alias:@/utils/tenantStorageScopeRuntime={account}",
            f"--outfile={sdk_file}",
        ],
        check=True,
        cwd=frontend,
    )

    @workspace.get("/host-sdk.js")
    def sdk():
        return Response(sdk_file.read_bytes(), media_type="text/javascript")

    @workspace.get("/")
    def shell():
        return HTMLResponse("""
<main id="mount"></main><script type="module">
import {loadRuntimeMod, createRuntimeModSdk} from '/host-sdk.js'
const response = await fetch('/api/mods/runtime/xcagi-crm')
const {data} = await response.json()
const mod = await loadRuntimeMod(data)
const controller = new AbortController()
window.dispose = await mod.mount(document.querySelector('#mount'),
  createRuntimeModSdk(data, {path: data.routes[0].path, query:{}}, controller.signal, () => {}))
</script>""")

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(16)
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(workspace, log_level="error"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            runner = Path(__file__).with_name("crm_workspace_browser.cjs")
            subprocess.run([node, str(runner), url, browser], cwd=frontend, check=True, timeout=65)
        finally:
            server.should_exit = True
            thread.join(timeout=5)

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
        order_id = response.json()["data"]["quote"]["id"]
        confirm = path + "/quotes/1/confirm"
        for _ in range(2):
            response = client.post(confirm)
            assert response.status_code == 200 and response.json()["success"] is True
            assert response.json()["data"]["quote"]["state"] == "confirmed"
        with owned_tenant_scope(1), mod_accounts.sessions.begin() as db:
            SalesLifecycleService(db, tenant_id=1).cancel(order_id)
        client.cookies.set("session_id", "mod-session-2")
        hidden = client.post(confirm)
        assert hidden.status_code == 404
        client.cookies.set("session_id", "mod-session-1")
        response = client.post(confirm)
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
