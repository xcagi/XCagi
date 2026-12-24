"""Regression tests for unregistered tool permission placeholders, unified document
model chain, and anti-loop / planning-stop artifact preservation."""

from __future__ import annotations

import logging
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from app.application.agent_orchestrator import tool_permission as perm
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


@pytest.fixture
def fake_rbac_db(monkeypatch):
    codes = {"shipment.create", "product.view", "tool.excel_analysis.read"}

    class _Query:
        def all(self):
            return [(code,) for code in codes]

    class _DB:
        def get_bind(self):
            return SimpleNamespace(url="sqlite:///fake-rbac-test")

        def query(self, _col):
            return _Query()

    @contextmanager
    def _get_db():
        yield _DB()

    monkeypatch.setattr(perm, "get_host_db", _get_db)
    monkeypatch.setattr(perm, "_DB_RBAC_CACHE", ("", 0.0, frozenset()))
    return codes


def _denial(monkeypatch, tool_id, action, permission, granted):
    class _Auth:
        def has_permission(self, _actor, code):
            return code in granted

    monkeypatch.setattr(
        "app.domain.shared_services.auth_service.get_auth_service", lambda: _Auth()
    )
    actor = SimpleNamespace(id=3, username="user3", role="user", tenant_id=2)
    spec = SimpleNamespace(
        tool_id=tool_id,
        action=action,
        permission=permission,
        policy={"data_scope": "tenant"},
    )
    return perm.actor_tool_denial(
        tool_id,
        action,
        {"_actor_authorization": {"scope": "test"}, "tenant_id": "2"},
        {},
        resolved_actor=actor,
        resolved_spec=spec,
    )


def test_unseeded_office_fallback_permission_not_blocked(monkeypatch, fake_rbac_db):
    assert (
        _denial(
            monkeypatch,
            "generate_office_document",
            "execute",
            "tool.generate_office_document.execute",
            set(),
        )
        is None
    )


def test_seeded_rbac_and_bare_prefix_permissions_still_enforced(monkeypatch, fake_rbac_db):
    assert (
        _denial(monkeypatch, "excel_analysis", "read", "tool.excel_analysis.read", set()) is not None
    )
    assert _denial(monkeypatch, "aiopen", "ui_click", "aiopen.ui_click", set()) is not None
    assert (
        _denial(monkeypatch, "shipment", "create", "shipment.create", {"shipment.create"}) is None
    )


def test_db_registered_custom_permission_still_enforced(monkeypatch, fake_rbac_db):
    fake_rbac_db.add("tool.custom_registered.execute")
    assert (
        _denial(monkeypatch, "custom_registered", "execute", "tool.custom_registered.execute", set())
        is not None
    )


def _fake_modstore_adapter():
    class _Adapter:
        auth_token = "tok-owner"
        default_provider = "litellm"
        default_model = "xcmax-xiaomi-fast"
        user_id = None

        def resolve_default_route(self):
            return ("litellm", "xcmax-xiaomi-fast")

        def chat_completion_sync(self, **kw):
            self.last_call = kw
            return {"choices": [{"message": {"content": '{"title":"出货单","sections":[]}'}}]}

    return _Adapter()


def test_create_document_completion_uses_owner_platform_model_without_response_format(
    monkeypatch,
):
    from app.infrastructure.llm import client as llm
    from app.domain.shared_services.conversation import modstore_adapter as modstore_mod

    adapter = _fake_modstore_adapter()
    monkeypatch.setattr(
        modstore_mod.ModstorePlatformAdapter, "from_session", staticmethod(lambda auth_token: adapter)
    )
    monkeypatch.setattr("app.http.request_context.get_current_http_request", lambda: None)
    monkeypatch.setattr(
        "app.infrastructure.llm.model_admission.current_model_owner_id", lambda: "3"
    )
    monkeypatch.setattr(
        "app.application.market_account.latest_session_market_token",
        lambda user_id=None: "tok-owner" if user_id == 3 else "",
    )
    monkeypatch.setattr(llm, "resolve_mode", lambda: "online")

    out = llm.create_document_completion(
        messages=[{"role": "user", "content": "生成一张出货单"}], timeout=30
    )
    assert "出货单" in out.choices[0].message.content
    assert adapter.last_call["model"] == "litellm/xcmax-xiaomi-fast"
    assert "response_format" not in adapter.last_call


def test_resolve_account_platform_client_prefers_authenticated_request(monkeypatch):
    from app.infrastructure.llm import client as llm
    from app.domain.shared_services.conversation import modstore_adapter as modstore_mod

    adapter = _fake_modstore_adapter()
    fake_client = modstore_mod.ModstoreOpenAICompatibleClient(adapter)
    monkeypatch.setattr(
        modstore_mod, "create_modstore_openai_client_from_request", lambda req: fake_client
    )
    sentinel_request = object()
    monkeypatch.setattr(
        "app.http.request_context.get_current_http_request", lambda: sentinel_request
    )
    monkeypatch.setattr(
        "app.application.market_account.latest_session_market_token",
        lambda user_id=None: (_ for _ in ()).throw(AssertionError("must not use owner fallback")),
    )
    resolved = llm._resolve_account_platform_client()
    assert resolved is not None and resolved[0] is fake_client


def test_kitten_document_generate_uses_request_scope(monkeypatch, caplog):
    from app.fastapi_routes import ai_kitten

    seen = {}

    @contextmanager
    def _scope(req):
        seen["scoped"] = True
        yield

    monkeypatch.setattr("app.application.modstore_conversation_app.request_model_scope", _scope)
    monkeypatch.setattr(
        "app.application.facades.kitten_facade.generate_office_file",
        lambda p, f: (b"PK\x03\x04demo", "test.docx"),
    )
    monkeypatch.setattr(ai_kitten, "_trace_kitten_route", lambda *a, **kw: {})
    monkeypatch.setattr(ai_kitten, "_agent_run_headers", lambda t, h: h)

    req = SimpleNamespace(headers={}, state=SimpleNamespace())
    resp = ai_kitten.kitten_document_generate(req, {"prompt": "测试报价单", "format": "docx"})
    assert resp.status_code == 200
    assert seen["scoped"] is True

    def _boom(p, f):
        raise RuntimeError("模型服务请求失败")

    monkeypatch.setattr("app.application.facades.kitten_facade.generate_office_file", _boom)
    with caplog.at_level(logging.ERROR):
        err = ai_kitten.kitten_document_generate(req, {"prompt": "测试报价单", "format": "docx"})
    assert err.status_code == 503
    assert "模型服务请求失败" in caplog.text


def test_antiloop_counts_checked_read_success_as_progress(trusted_actor):
    from tests.test_application.test_xiaox_binding import make_binding

    store, run, grant = make_binding(trusted_actor())
    generation = grant.binding.metadata["generation"]
    for index in range(8):
        args = {"dataset_id": "office-docking", "query": f"keyword-{index}"}
        store.admit_tool_invocation(run.run_id, "execute_action", args, generation=generation)
        store.observe_tool_result(
            run.run_id,
            "execute_action",
            args,
            {
                "success": True,
                "verified": False,
                "contract_checked": True,
                "status": "completed",
                "tool_calls": [
                    {
                        "tool_id": "dataset_rag",
                        "action": "query",
                        "params": args,
                        "status": "completed",
                        "output": {"answer": f"answer-{index}", "rows": [index]},
                    }
                ],
            },
            generation=generation,
        )
    saved = store.get(run.run_id)
    assert "tool_call_limit" not in saved.metadata
    assert saved.metadata["tool_no_business_progress"] == 0


def test_antiloop_still_stops_failed_execution_streak(trusted_actor):
    from tests.test_application.test_xiaox_binding import make_binding

    store, run, grant = make_binding(trusted_actor())
    generation = grant.binding.metadata["generation"]
    for index in range(6):
        args = {"dataset_id": "office-docking", "query": f"bad-{index}"}
        store.admit_tool_invocation(run.run_id, "execute_action", args, generation=generation)
        store.observe_tool_result(
            run.run_id,
            "execute_action",
            args,
            {"success": False, "status": "failed", "error_code": f"err-{index}"},
            generation=generation,
        )
    saved = store.get(run.run_id)
    assert saved.metadata["tool_call_limit"]["reason"] == "tool_loop_detected"


def test_planning_stop_keeps_artifacts_and_clear_chat_text():
    from app.application.agent_runtime.chat import runtime_chat_files, runtime_chat_payload

    files = [{"file_name": "报价单.xlsx", "download_url": "/api/files/x"}]
    result = {
        "ok": False,
        "business_completed": False,
        "execution_state": "blocked",
        "exit_status": "blocked",
        "reconciliation_required": True,
        "planning_stop_reason": "tool_loop_detected",
        "output": "本轮草稿",
        "output_artifacts": files,
        "business_receipts": [],
        "run_id": "run_abc",
    }
    assert runtime_chat_files(result) == files
    payload = runtime_chat_payload(result, conversation_id="c1")
    assert "请勿重复提交" not in payload["message"]
    assert "已生成文件已保留" in payload["message"]
