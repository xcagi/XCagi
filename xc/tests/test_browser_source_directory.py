"""Original knowledge view and host-authenticated HTTP in sandboxed Chromium."""

import json
import os
import socket
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

import pytest
import uvicorn
from fastapi.middleware.cors import CORSMiddleware

from app.db.models.permission import Role
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.fixtures.browser_runtime import browser_executable as browser_executable
from tests.fixtures.browser_runtime import playwright_runtime as playwright_runtime
from tests.test_application.test_document_directory import directory as directory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(
        os.environ.get("XCAGI_SOURCE_DIRECTORY_BROWSER") != "1",
        reason="Explicit original source directory browser acceptance",
    ),
]
FHD = Path(__file__).resolve().parents[1]


def test_original_knowledge_view_pages_and_filters_native_sources(
    directory, browser_executable, tmp_path
):
    from playwright.sync_api import expect, sync_playwright

    evidence = Path(os.environ["XCAGI_SOURCE_DIRECTORY_EVIDENCE_DIR"])
    evidence.mkdir(parents=True, exist_ok=True)
    source_dirty = bool(
        subprocess.check_output(["git", "status", "--porcelain"], cwd=FHD, text=True).strip()
    )
    _, host, (owner, _, _, _) = directory
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    api_port = sock.getsockname()[1]
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        web_port = reserved.getsockname()[1]
    host.add_middleware(
        CORSMiddleware,
        allow_origins=[f"http://127.0.0.1:{web_port}"],
        allow_credentials=True,
        allow_methods=["GET"],
        allow_headers=["*"],
    )
    server = uvicorn.Server(
        uvicorn.Config(host, host="127.0.0.1", port=api_port, log_level="error", access_log=False)
    )
    thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
    thread.start()
    front = FHD / "frontend"
    html = front / ".codex-source-directory-acceptance.html"
    assert not html.exists()
    html.write_text(
        """<!doctype html><html lang="zh"><meta charset="utf-8"><title>知识资料目录验收</title><style>html,body,#app{height:100%;margin:0}</style><main id="app"></main><script type="module">import {createApp} from 'vue';import {createPinia} from 'pinia';import '/src/styles/tokens.css';import '/src/styles/css/base.css';import '/src/styles/css/office-theme.css';import '/src/styles/css/interaction-surfaces.css';import 'font-awesome/css/font-awesome.min.css';import View from '/src/views/PersyKnowledgeView.vue';createApp(View).use(createPinia()).mount('#app');</script></html>"""
    )
    env = os.environ.copy()
    env.update(
        VITE_API_BASE=f"http://127.0.0.1:{api_port}",
        VITE_DEV_PORT=str(web_port),
        VITE_XCAGI_PRODUCT_SKU="enterprise",
    )
    log = (tmp_path / "directory-vite.log").open("w")
    process = subprocess.Popen(
        [
            "node",
            str(front / "node_modules/vite/bin/vite.js"),
            "--host",
            "127.0.0.1",
            "--port",
            str(web_port),
            "--strictPort",
        ],
        cwd=front,
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    errors = []
    responses = []
    try:
        for _ in range(200):
            assert process.poll() is None, "Original Vite exited"
            if server.started:
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{web_port}/" + html.name, timeout=0.2)
                    break
                except OSError:
                    pass
            time.sleep(0.1)
        else:
            raise AssertionError("Original source candidate not ready")
        with sync_playwright() as driver:
            browser = driver.chromium.launch(
                executable_path=browser_executable, headless=True, chromium_sandbox=True
            )
            context = browser.new_context(
                extra_http_headers=owner.headers, viewport={"width": 1440, "height": 1000}
            )
            page = context.new_page()
            page.on("pageerror", lambda error: errors.append(str(error)))

            def read_response(response):
                if "/api/knowledge/v1/" in response.url and "/documents?" in response.url:
                    body = response.body()
                    payload = json.loads(body)
                    responses.append(
                        {
                            "status": response.status,
                            "bytes": len(body),
                            "rows": len(payload.get("documents", [])),
                            "total": payload.get("total"),
                            "offset": payload.get("offset"),
                            "limit": payload.get("limit"),
                        }
                    )

            page.on("response", read_response)
            page.goto(f"http://127.0.0.1:{web_port}/" + html.name)
            page.get_by_role("tab", name="来源", exact=True).wait_for(timeout=30000)
            started = time.perf_counter()
            page.get_by_role("tab", name="来源", exact=True).click()
            expect(page.locator(".source-row")).to_have_count(50, timeout=30000)
            first_render_ms = (time.perf_counter() - started) * 1000
            expect(page.locator(".source-total")).to_have_text("50 / 5000 个来源")
            page.screenshot(path=str(evidence / "source-directory-first-page.png"), full_page=True)
            page.get_by_role("button", name="下一页", exact=True).click()
            expect(page.locator(".source-row").first).to_contain_text("合同-00050.pdf")
            page.locator(".source-pagination select").select_option("100")
            expect(page.locator(".source-row")).to_have_count(100)
            form = page.get_by_role("search", name="筛选资料来源")
            form.get_by_role("searchbox").fill("DOC-04999")
            form.get_by_role("textbox").fill("末页")
            form.get_by_role("button", name="筛选", exact=True).click()
            expect(page.locator(".source-row")).to_have_count(1)
            expect(page.locator(".source-row")).to_contain_text("合同-04999.pdf")
            expect(page.locator(".source-total")).to_have_text("1 / 1 个来源")
            page.screenshot(
                path=str(evidence / "source-directory-last-source-filter.png"), full_page=True
            )
            page.locator(".source-row__select").click()
            expect(page.locator(".brain-inspector")).to_contain_text("合同-04999.pdf")
            page.get_by_role("button", name="清除筛选", exact=True).click()
            expect(page.locator(".source-row")).to_have_count(100)
            with owner.factory.begin() as db:
                role = db.query(Role).filter_by(name="directory-read").one()
                role.permissions.clear()
            page.get_by_role("button", name="刷新知识网络", exact=True).click()
            expect(page.locator(".source-row")).to_have_count(0)
            expect(page.locator(".list-view [role='alert']")).to_contain_text("当前账号无权")
            expect(page.locator(".brain-inspector")).not_to_contain_text("合同-04999.pdf")
            page.screenshot(
                path=str(evidence / "source-directory-permission-revoked.png"), full_page=True
            )
            assert not errors, errors
            assert responses and all(row["rows"] <= 100 for row in responses)
            receipt = {
                "source_sha": subprocess.check_output(
                    ["git", "rev-parse", "HEAD"], cwd=FHD, text=True
                ).strip(),
                "uncommitted_candidate": source_dirty,
                "original_knowledge_view_and_vite": True,
                "real_original_host_session_role_and_service": True,
                "chromium_sandbox": True,
                "browser": browser.version,
                "synthetic_authorized_sources": 5000,
                "first_source_page_render_ms": first_render_ms,
                "response_pages": responses,
                "last_source_keyword_and_tag_filter": True,
                "native_permission_revocation": True,
                "production_or_installed_desktop_acceptance": False,
            }
            (evidence / "source-directory-native-browser.json").write_text(
                json.dumps(receipt, ensure_ascii=False, indent=2) + "\n"
            )
            browser.close()
    finally:
        process.terminate()
        process.wait(timeout=15)
        log.close()
        server.should_exit = True
        thread.join(timeout=10)
        html.unlink(missing_ok=True)
