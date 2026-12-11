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

from app.application.dataset_rag.models import DatasetDocument, _DatasetState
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
    directory, browser_executable, tmp_path, trusted_actor, monkeypatch
):
    from playwright.sync_api import expect, sync_playwright

    evidence = Path(os.environ["XCAGI_SOURCE_DIRECTORY_EVIDENCE_DIR"])
    evidence.mkdir(parents=True, exist_ok=True)
    source_dirty = bool(
        subprocess.check_output(["git", "status", "--porcelain"], cwd=FHD, text=True).strip()
    )
    from app.application.agent_orchestrator import AgentOrchestrator
    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
    from app.application.dataset_rag.models import DatasetAccessContext
    from app.application.persy_memory_app_service import PersyMemoryApplicationService
    from app.application.persy_memory_utils import _memory_owner_id
    from app.db.models.tenant import Tenant
    from app.domain.shared_services.user_memory_service import UserMemoryService, UserMemoryStore
    from tests.test_application.test_agent_user_decision_pause import _approve_and_execute

    service, host, _ = directory
    owner = trusted_actor(
        tenant_id=7, role="projection-directory", permissions=["dataset.read", "dataset.write"]
    )
    with owner.factory.begin() as db:
        db.add(Tenant(id=7, code="native-projection", owner_user_id=owner.user_id))
    repository = SQLAlchemyAgentRunRepository(session_factory=owner.factory)
    monkeypatch.setattr(
        "app.application.agent_orchestrator.orchestrator.get_agent_run_repository",
        lambda: repository,
    )
    monkeypatch.setenv("MODEL_USAGE_WALLET_BACKEND", "audit")
    monkeypatch.setenv("MODEL_USAGE_WALLET_REQUIRED", "0")
    monkeypatch.setenv("MODEL_USAGE_LEDGER_PATH", str(tmp_path / "usage.json"))
    monkeypatch.setenv("XCAGI_TOOL_IDEMPOTENCY_PATH", str(tmp_path / "claims.sqlite"))
    monkeypatch.setenv("DATASET_RAG_STORE_PATH", str(service._repository.storage_path))
    monkeypatch.setenv("DATASET_RAG_VECTOR_INDEX_PATH", str(tmp_path / "vectors.sqlite"))
    monkeypatch.setattr(UserMemoryStore, "_instance", None)
    monkeypatch.setattr(UserMemoryService, "_instance", None)
    memory_store = UserMemoryService(storage_type="memory")
    memory_service = PersyMemoryApplicationService(memory_store)
    monkeypatch.setattr(
        "app.fastapi_routes.knowledge_v1._persy_memory_service", lambda: memory_service
    )
    memory_access = DatasetAccessContext(
        actor_id=str(owner.user_id),
        tenant_id="7",
        permissions=frozenset({"dataset.read", "dataset.write"}),
    )

    def seed_memory(statement, key):
        result = memory_store.propose_memory_candidate(
            _memory_owner_id(memory_access),
            "preference",
            key,
            {"statement": statement},
            source="native-synthetic-fixture",
        )
        assert result.get("created") is True, result
        pending = memory_service.list_memories(access_context=memory_access, status="pending")
        memory = next(row for row in pending["memories"] if row["statement"] == statement)
        confirmed = memory_service.mutate(
            access_context=memory_access, memory_id=memory["memory_id"], action="confirm"
        )
        assert confirmed["success"], confirmed
        return memory["memory_id"]

    original_memory = seed_memory("验收原记忆：每周二核对", "native-original-memory")
    # A second real, authorized snapshot exercises the original consumers after
    # Sources skips their graph requests; no API response is substituted.
    secondary = _DatasetState(dataset_id="projection-secondary")
    secondary.documents["secondary-document"] = DatasetDocument(
        document_id="secondary-document",
        source="切换空间后原件.pdf",
        parser="text",
        text_length=10,
        chunk_count=0,
        tenant_id="7",
    )
    with service._repository.lock:
        service._repository.datasets[secondary.dataset_id] = secondary
        service._repository._persist_locked()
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
        allow_methods=["GET", "DELETE"],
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
            page.locator(".dataset-switch select").select_option("persy-knowledge")
            page.get_by_role("tab", name="记忆", exact=True).click()
            expect(page.locator(".memory-row")).to_contain_text(["验收原记忆：每周二核对"])
            page.get_by_role("tab", name="来源", exact=True).click()
            removed_memory = page.request.delete(
                f"http://127.0.0.1:{api_port}/api/knowledge/v1/datasets/persy-knowledge/memories/{original_memory}?reason=native-fixture",
                headers=owner.headers,
            )
            assert removed_memory.status == 200 and removed_memory.json()["success"]
            seed_memory("验收新记忆：每周三核对", "native-current-memory")
            page.get_by_role("button", name="刷新知识网络", exact=True).click()
            page.get_by_role("tab", name="记忆", exact=True).click()
            expect(page.locator(".memory-row")).to_contain_text(["验收新记忆：每周三核对"])
            expect(page.locator(".memory-row")).not_to_contain_text("验收原记忆")
            page.get_by_role("tab", name="来源", exact=True).click()
            # Original Sources -> Cards must fetch this dataset's current graph.
            page.locator(".dataset-switch select").select_option(secondary.dataset_id)
            expect(page.locator(".source-row")).to_have_count(1)
            page.get_by_role("tab", name="卡片", exact=True).click()
            expect(page.locator(".node-card")).to_contain_text(["切换空间后原件.pdf"])
            expect(page.locator(".node-card")).not_to_contain_text("合同-04999")
            # Delete through the original UI, confirmation and authenticated API.
            page.get_by_role("tab", name="来源", exact=True).click()
            expect(page.locator(".source-row")).to_have_count(1)
            page.once("dialog", lambda dialog: dialog.accept())
            with page.expect_response(lambda reply: reply.request.method == "DELETE") as deletion:
                page.get_by_role("button", name="删除资料", exact=True).click()
            pending = deletion.value.json()
            assert deletion.value.status == 202 and pending["pending_approval"] is True
            assert (
                "secondary-document" in service._repository.datasets[secondary.dataset_id].documents
            )
            run = repository.get(pending["run_id"])
            assert run is not None and run.status == "waiting_user" and not run.tool_calls
            # Use the existing real actor-bound approval and original dispatcher;
            # the initial UI confirmation does not bypass the execution grant.
            completed = _approve_and_execute(AgentOrchestrator(repository=repository), run, owner)
            assert completed.run_id == run.run_id
            assert completed.tool_calls, completed
            call = completed.tool_calls[-1]
            assert call.output["success"] is True
            # This action currently has no registered formal readback verifier.
            # Preserve the inconclusive receipt; independently inspect the file
            # solely to test stale UI projections after the actual effect.
            verification = call.metadata["verification"]
            formal_delete_verified = verification["accepted"] is True
            assert formal_delete_verified or verification["status"] == "inconclusive"
            page.get_by_role("button", name="刷新知识网络", exact=True).click()
            expect(page.locator(".source-row")).to_have_count(0)
            # The original worker has an independent process-local repository.
            # Read its persisted effect rather than the parent's old dict object.
            persisted = json.loads(service._repository.storage_path.read_text())
            assert not persisted["datasets"][secondary.dataset_id]["documents"]
            page.get_by_role("tab", name="卡片", exact=True).click()
            expect(page.locator(".node-card")).to_have_count(0)
            page.get_by_role("tab", name="图谱", exact=True).click()
            expect(page.get_by_label("图谱状态")).to_contain_text("0")
            page.get_by_role("tab", name="记忆", exact=True).click()
            expect(page.locator(".memory-row")).to_have_count(0)
            page.get_by_role("tab", name="来源", exact=True).click()
            page.locator(".dataset-switch select").select_option("docs")
            expect(page.locator(".source-row")).to_have_count(100)
            with owner.factory.begin() as db:
                role = db.query(Role).filter_by(name="projection-directory").one()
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
                "current_projection_after_source_dataset_switch": True,
                "native_governed_memory_refresh_after_source_mutation": True,
                "native_ui_delete_reflected_in_cards_graph_and_memories": True,
                "original_delete_approval_and_actor_bound_dispatch": True,
                "formal_delete_result_verified": formal_delete_verified,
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
