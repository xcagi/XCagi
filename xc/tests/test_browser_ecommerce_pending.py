"""Original signed ecommerce Mod, real host routes, SQLite and Vue in Chromium."""

import hashlib
import json
import os
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI

from app.db.models.tenant import Tenant
from app.db.models.user import Session as LoginSession
from app.enterprise.mod_entitlements import request_entitlement_scope, set_session_entitlements
from app.fastapi_routes.mods_routes import get_mods_router
from app.infrastructure.mods import mod_manager
from app.infrastructure.mods.install_receipts import read_verified_install
from app.infrastructure.mods.mod_auth import ModContextMiddleware
from app.infrastructure.mods.package import ModPackage
from app.infrastructure.mods.registry import ModRegistry
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.fixtures.browser_runtime import browser_executable as browser_executable
from tests.fixtures.browser_runtime import playwright_runtime as playwright_runtime

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(
        os.environ.get("XCAGI_MOD_CANDIDATE_BROWSER") != "1",
        reason="Set XCAGI_MOD_CANDIDATE_BROWSER=1 for original ecommerce UI acceptance",
    ),
]
ROOT = Path(__file__).resolve().parents[1]
MOD = "ecommerce-retail-industry"


def test_original_signed_ecommerce_pending_ui(
    tmp_path, monkeypatch, trusted_actor, browser_executable
):
    from playwright.sync_api import sync_playwright

    assert os.environ.get("XCAGI_MOD_CANDIDATE_EVIDENCE_DIR")
    evidence = Path(os.environ["XCAGI_MOD_CANDIDATE_EVIDENCE_DIR"])
    evidence.mkdir(parents=True, exist_ok=True)
    mods = tmp_path / "mods"
    mods.mkdir()
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path / "data"))
    manager = mod_manager.ModManager(str(mods))
    monkeypatch.setattr(mod_manager, "get_mod_manager", lambda: manager)
    monkeypatch.setattr(ModRegistry, "_instance", ModRegistry())
    key = Ed25519PrivateKey.generate()
    pem = tmp_path / "fixture-signing-key.pem"
    pem.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    pem.chmod(0o600)
    monkeypatch.setattr(
        "app.infrastructure.mods.trusted_keys.load_trusted_public_keys", lambda: [key.public_key()]
    )
    owner = trusted_actor(tenant_id=71, mod_id=MOD)
    with owner.factory.begin() as db:
        db.add(Tenant(id=71, code="ecommerce-browser-fixture", owner_user_id=owner.user_id))
        session = db.get(LoginSession, owner.session_row_id)
        session.market_user_id = 73
        session.entitled_mod_ids_json = json.dumps([MOD])
    host = FastAPI()
    host.add_middleware(ModContextMiddleware)
    host.include_router(get_mods_router())
    with request_entitlement_scope():
        set_session_entitlements(
            market_user_id=73,
            market_username="isolated-ecommerce-test",
            entitled_client_mod_ids={MOD},
        )
        bridge = ModPackage(str(ROOT / "mods/bridge/xcagi-erp-domain-bridge")).create_package(
            str(tmp_path / "packages"), include_signature=True, private_key=str(pem)
        )
        ok, detail, _ = manager.install_mod_package(bridge, owner_scope="tenant:71")
        assert ok, detail
        package = ModPackage(str(ROOT / "mods/industry" / MOD)).create_package(
            str(tmp_path / "packages"), include_signature=True, private_key=str(pem)
        )
        ok, detail, _ = manager.install_mod_package(package, owner_scope="tenant:71")
        assert ok, detail
        assert mod_manager._register_single_mod_http_routes(host, manager, MOD)
    install = read_verified_install(MOD, mods_root=str(mods))
    assert install["package_version"] == "1.0.2"
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    api = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(host, host="127.0.0.1", port=api, log_level="error", access_log=False)
    )
    thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        web = reserved.getsockname()[1]
    frontend = ROOT / "frontend"
    html = frontend / ".codex-ecommerce-acceptance.html"
    assert not html.exists()
    view = "/@fs" + str(ROOT / "mods/industry" / MOD / "frontend/views/FulfillmentReview.vue")
    html.write_text(
        '<!doctype html><html lang="zh"><meta charset="utf-8"><main id="app"></main><script type="module">import {createApp} from "vue";import {createRouter,createWebHistory} from "vue-router";import View from '
        + json.dumps(view)
        + ';createApp(View).use(createRouter({history:createWebHistory(),routes:[{path:"/:pathMatch(.*)*",component:{template:"<div/>"}}]})).mount("#app");</script></html>'
    )
    env = {
        **os.environ,
        "VITE_API_BASE": f"http://127.0.0.1:{api}",
        "VITE_DEV_PORT": str(web),
        "VITE_XCAGI_PRODUCT_SKU": "enterprise",
    }
    log = (tmp_path / "ecommerce-vite.log").open("w")
    process = subprocess.Popen(
        [
            "node",
            str(frontend / "node_modules/vite/bin/vite.js"),
            "--host",
            "127.0.0.1",
            "--port",
            str(web),
            "--strictPort",
        ],
        cwd=frontend,
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    errors = []
    try:
        import urllib.request

        for _ in range(200):
            assert process.poll() is None, "original Vite terminated"
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{web}/", timeout=0.2)
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise AssertionError("original Vite not ready")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=browser_executable, headless=True, chromium_sandbox=True
            )
            context = browser.new_context(
                extra_http_headers=owner.headers, viewport={"width": 1400, "height": 1000}
            )
            base = f"http://127.0.0.1:{api}/api/mod/{MOD}"
            listing = base + "/handovers"
            for i in range(53):
                response = context.request.post(
                    listing,
                    data={
                        "code": f"A{i:03}",
                        "subject": "SKU-7",
                        "source_ref": "ERP-1",
                        "receiver": "自提点",
                        "expected": "5",
                        "unit": "件",
                    },
                )
                assert response.status == 201, response.text()
                response = context.request.post(
                    listing + f"/A{i:03}/receipts",
                    data={
                        "code": "POD",
                        "evidence": f"物流凭证-{i}",
                        "accepted": "3" if i == 0 else "0",
                        "rejected": "1",
                        "reason": "缺件",
                        "revision": 1,
                    },
                )
                assert response.status == 201, response.text()
            response = context.request.post(
                listing,
                data={
                    "code": "B000",
                    "subject": "SKU-8",
                    "source_ref": "ERP-10",
                    "receiver": "另一自提点",
                    "expected": "2",
                    "unit": "单",
                },
            )
            assert response.status == 201, response.text()
            page = context.new_page()
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(f"http://127.0.0.1:{web}/" + html.name)
            page.get_by_role("heading", name="待确认交接单（当前页）", exact=True).wait_for(
                timeout=20000
            )
            lists = page.locator("section.fulfillment-review > ul")
            assert lists.nth(1).locator("li").count() == 50
            assert lists.nth(2).locator("li").count() == 50
            assert "交接单 A000" in lists.nth(1).inner_text()
            page.screenshot(path=str(evidence / "ecommerce-pending-first-page.png"), full_page=True)
            page.get_by_role("button", name="待确认下一页", exact=True).click()
            page.get_by_role("button", name="待确认返回第一页", exact=True).wait_for()
            assert lists.nth(1).locator("li").count() == 4
            assert "A050" in lists.nth(1).inner_text() and "B000" in lists.nth(1).inner_text()
            assert "交接单 A000" in lists.nth(2).inner_text()
            page.get_by_role("button", name="差异下一页", exact=True).click()
            page.get_by_role("button", name="差异返回第一页", exact=True).wait_for()
            assert lists.nth(2).locator("li").count() == 3
            assert lists.nth(1).locator("li").count() == 4
            page.get_by_role("textbox", name="平台履约单号", exact=True).fill("ERP-1")
            page.get_by_role("button", name="核对 / 刷新", exact=True).click()
            page.get_by_role("button", name="待确认下一页", exact=True).wait_for()
            assert lists.nth(1).locator("li").count() == 50 and "A000" in lists.nth(1).inner_text()
            assert "ERP-10" not in page.locator("section").inner_text()
            response = context.request.post(
                listing + "/A000/receipts",
                data={
                    "code": "FINAL",
                    "evidence": "补交签收",
                    "accepted": "1",
                    "rejected": "0",
                    "revision": 2,
                },
            )
            assert response.status == 201, response.text()
            page.get_by_role("button", name="核对 / 刷新", exact=True).click()
            page.get_by_role("button", name="待确认下一页", exact=True).wait_for()
            assert "交接单 A000" not in lists.nth(1).inner_text()
            assert "交接单 A000" in lists.nth(2).inner_text()
            assert "53 笔交接，52 笔待确认" in lists.nth(0).inner_text()
            page.screenshot(
                path=str(evidence / "ecommerce-pending-completed-dispatch.png"), full_page=True
            )
            assert not errors, errors
            result = {
                "source_sha": subprocess.check_output(
                    ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
                ).strip(),
                "package_version": install["package_version"],
                "package_sha256": install["package_sha256"],
                "real_signed_install": True,
                "fixture_signing_key_and_entitlements": True,
                "original_vue_component": True,
                "original_host_routes_and_sqlite": True,
                "module_id": MOD,
                "browser": browser.version,
                "chromium_sandbox": True,
                "dispatches": 54,
                "receipts": 54,
                "independent_pending_and_discrepancy_pages": True,
                "exact_applied_filter": True,
                "completed_dispatch_removed_but_original_discrepancy_retained": True,
                "production_or_market_acceptance": False,
                "page_errors": errors,
            }
            (evidence / "ecommerce-pending-native-browser-acceptance.json").write_text(
                json.dumps(result, indent=2) + "\n"
            )
            context.close()
            browser.close()
    finally:
        process.terminate()
        process.wait(timeout=10)
        log.close()
        html.unlink(missing_ok=True)
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()
        pem.unlink(missing_ok=True)
    assert not thread.is_alive()
