"""COVERAGE_RAMP Phase 1 round 2: domains routes ext (auth/conversation/misc/static/product compat)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from tests.fixtures.approved_capability_client import ApprovedCapabilityClient
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.test_application.test_memory_v2_agent_routes import _configure_runtime


def _route_client(router: APIRouter, *, app: FastAPI | None = None, headers=None) -> TestClient:
    app = app if app is not None else FastAPI()
    app.include_router(router)
    return TestClient(app, raise_server_exceptions=False, headers=headers)


@pytest.fixture
def conv_compat_client() -> TestClient:
    from app.fastapi_routes.domains.conversation import chat_routes

    return _route_client(chat_routes.router)


@patch(
    "app.fastapi_routes.domains.conversation.chat_routes.execute_compat_chat",
    new_callable=AsyncMock,
)
def test_ai_chat_unified_compat(mock_exec: AsyncMock, conv_compat_client: TestClient) -> None:
    mock_exec.return_value = {"success": True, "response": "ok"}
    r = conv_compat_client.post("/ai/chat", json={"message": "hi"})
    assert r.status_code == 200
    assert r.json()["success"] is True


@patch(
    "app.fastapi_routes.domains.conversation.chat_routes.execute_compat_chat_batch",
    new_callable=AsyncMock,
)
def test_ai_chat_batch_compat(mock_exec: AsyncMock, conv_compat_client: TestClient) -> None:
    mock_exec.return_value = {"success": True, "responses": []}
    r = conv_compat_client.post("/ai/chat/batch", json={"messages": ["a", "b"]})
    assert r.status_code == 200


def test_ai_context_get_clear(conv_compat_client: TestClient) -> None:
    r = conv_compat_client.get("/ai/context", params={"user_id": "u1"})
    assert r.status_code == 200
    assert r.json()["success"] is True
    r2 = conv_compat_client.post("/ai/context/clear", json={})
    assert r2.status_code == 200


@patch("app.middleware.chat_stream_limit.acquire_chat_stream_slot", return_value=False)
def test_ai_stream_limit_429(mock_slot: MagicMock, conv_compat_client: TestClient) -> None:
    r = conv_compat_client.post("/ai/chat/stream", json={"message": "hi"})
    assert r.status_code == 429
    assert r.json()["code"] == "CHAT_STREAM_LIMIT"


# ---------------------------------------------------------------------------
# Auth routes (extended)
# ---------------------------------------------------------------------------


@pytest.fixture
def auth_client() -> TestClient:
    from app.fastapi_routes.domains.auth import routes as auth_routes

    return _route_client(auth_routes.router)


@patch("app.application.auth_app_service.get_auth_app_service")
def test_auth_session_validate_no_session(mock_get: MagicMock, auth_client: TestClient) -> None:
    with patch.object(
        __import__("app.fastapi_routes.domains.auth.auth_routes", fromlist=["routes"]),
        "session_id_from_request",
        return_value=None,
    ):
        r = auth_client.get("/api/auth/session/validate")
    assert r.status_code == 200
    body = r.json()
    assert body.get("valid") is False or body.get("success") is False


def test_auth_register_validation(auth_client: TestClient) -> None:
    r = auth_client.post("/api/auth/register", json={})
    assert r.status_code in (400, 422, 200)


def test_auth_login_missing_password(auth_client: TestClient) -> None:
    r = auth_client.post("/api/auth/login", json={"username": "u"})
    assert r.status_code == 200
    body = r.json()
    assert body.get("success") is False or "密码" in str(body.get("message", ""))


# ---------------------------------------------------------------------------
# Static routes (extended)
# ---------------------------------------------------------------------------


@pytest.fixture
def static_client(tmp_path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    from app.fastapi_routes.domains.static import routes as static_routes

    vue_dist = tmp_path / "templates" / "vue-dist"
    vue_dist.mkdir(parents=True)
    (vue_dist / "index.html").write_text("<html>spa</html>", encoding="utf-8")
    (vue_dist / "favicon.ico").write_bytes(b"\x00\x00")
    (vue_dist / "manifest.webmanifest").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(static_routes, "get_base_dir", lambda: str(tmp_path))
    return _route_client(static_routes.router)


def test_static_favicon(static_client: TestClient) -> None:
    r = static_client.get("/favicon.ico")
    assert r.status_code == 200
    assert "image" in r.headers.get("content-type", "")


# ---------------------------------------------------------------------------
# Misc routes (extended)
# ---------------------------------------------------------------------------


@pytest.fixture
def misc_client() -> TestClient:
    from app.fastapi_routes.domains.misc import routes as misc_routes

    app = FastAPI()
    app.openapi = lambda: {"openapi": "3.0.0"}
    return _route_client(misc_routes.router, app=app)


def test_preferences_require_session_and_ignore_client_user_id(misc_client: TestClient) -> None:
    got = misc_client.get("/preferences", params={"user_id": "u2"}).json()
    assert got == {
        "success": True,
        "preferences": {},
        "data": {"user_id": None, "preferences": {}},
    }
    r = misc_client.post("/preferences", json={"key": "theme", "value": "dark"})
    assert r.status_code == 401


def test_preferences_persist_per_workspace_owner(misc_client: TestClient) -> None:
    store: dict[str, dict[str, str]] = {}
    svc = MagicMock()
    svc.get_all_preferences.side_effect = lambda owner: dict(store.get(owner, {}))
    svc.set_preference.side_effect = lambda o, k, v: store.setdefault(o, {}).update({k: v}) or True
    with (
        patch(
            "app.application.tenant_workspace_prefs.session_workspace_owner_id", return_value="t:7"
        ),
        patch(
            "app.domain.shared_services.user_preference_service.get_user_preference_service",
            return_value=svc,
        ),
    ):
        for key, value in (("aiMode", "offline"), ("pack", {"a": 1})):
            r = misc_client.post("/preferences", json={"key": key, "value": value})
            assert r.status_code == 200
        body = misc_client.get("/preferences", params={"user_id": "default"}).json()
    assert body["preferences"] == {"aiMode": "offline", "pack": '{"a": 1}'}
    assert body["data"]["user_id"] == "t:7"


def test_distillation_and_intent_packages(misc_client: TestClient) -> None:
    assert misc_client.get("/distillation/versions").json()["success"] is True
    assert misc_client.get("/intent-packages").json()["success"] is True
    assert misc_client.get("/intent_packages").json()["success"] is True


def test_tool_categories_list(misc_client: TestClient) -> None:
    r = misc_client.get("/tool-categories")
    assert r.status_code == 200


@pytest.fixture
def memory_actor(trusted_actor):
    return trusted_actor(user_id=7, role="admin", permissions=["memory_v2.read", "memory_v2.write"])


@pytest.fixture
def agent_repo(monkeypatch):
    from app.application.agent_orchestrator import InMemoryAgentRunRepository

    repo = InMemoryAgentRunRepository()
    monkeypatch.setattr(
        "app.application.agent_orchestrator.orchestrator.get_agent_run_repository", lambda: repo
    )
    return repo


@pytest.fixture
def approved_memory_client(
    misc_client, memory_actor, agent_repo, monkeypatch, tmp_path, local_tools
):
    from app.domain.shared_services.user_memory_service import reset_user_memory_service

    _configure_runtime(monkeypatch, tmp_path)
    try:
        yield ApprovedCapabilityClient(misc_client, agent_repo, memory_actor)
    finally:
        reset_user_memory_service()


def test_memory_v2_routes_lifecycle_and_preference_sync(approved_memory_client) -> None:
    import app.domain.shared_services.user_memory_service as memory_mod
    from app.application.agent_task_context import scoped_personal_memory_id

    misc_client = approved_memory_client
    memory_owner = scoped_personal_memory_id(misc_client.actor.context)
    created = misc_client.post(
        "/memory/v2/candidates",
        json={
            "user_id": "7",
            "memory_type": "preference",
            "key": "default_customer",
            "value": "七彩乐园",
            "confidence": 0.8,
            "source": "settings_ui",
            "evidence": [{"message": "总是给七彩乐园开单"}],
        },
        headers={"Idempotency-Key": "phase1-memory-propose"},
    )
    assert created.status_code == 200, created.text
    candidate = created.json()["candidate"]
    memory_id = candidate["memory_id"]

    pending = misc_client.get(
        "/memory/v2",
        params={"user_id": "7", "status": "pending"},
    ).json()
    assert pending["summary"]["by_status"]["pending"] == 1
    assert pending["memories"][0]["memory_id"] == memory_id

    confirmed = misc_client.post(
        f"/memory/v2/{memory_id}/confirm",
        json={"user_id": "7"},
        headers={"Idempotency-Key": "phase1-memory-confirm"},
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["memory"]["status"] == "active"

    svc = memory_mod.get_user_memory_service()
    assert svc.get_preference(memory_owner, "default_customer") == "七彩乐园"

    corrected = misc_client.patch(
        f"/memory/v2/{memory_id}",
        json={
            "user_id": "7",
            "key": "favorite_customer",
            "value": "彩虹乐园",
            "reason": "用户纠正名称",
        },
        headers={"Idempotency-Key": "phase1-memory-correct"},
    )
    assert corrected.status_code == 200, corrected.text
    assert corrected.json()["memory"]["key"] == "favorite_customer"
    assert svc.get_preference(memory_owner, "default_customer") is None
    assert svc.get_preference(memory_owner, "favorite_customer") == "彩虹乐园"

    summary = misc_client.get("/memory/v2/summary", params={"user_id": "7"}).json()
    assert summary["summary"]["by_status"]["active"] == 1
    assert "彩虹乐园" in summary["planner_context"]

    deleted = misc_client.delete(
        f"/memory/v2/{memory_id}",
        params={"user_id": "7", "reason": "用户删除"},
        headers={"Idempotency-Key": "phase1-memory-delete"},
    )
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["memory"]["status"] == "deleted"
    assert svc.get_preference(memory_owner, "favorite_customer") is None

    final_summary = misc_client.get("/memory/v2/summary", params={"user_id": "7"}).json()
    assert final_summary["summary"]["by_status"]["deleted"] == 1
    assert "无已确认记忆" in final_summary["planner_context"]


def test_memory_v2_routes_validate_type_and_status(misc_client: TestClient, memory_actor) -> None:
    misc_client.headers.update(memory_actor.headers)
    with patch("app.application.agent_orchestrator.AgentOrchestrator") as orchestrator:
        bad_type = misc_client.post(
            "/memory/v2/candidates",
            json={"user_id": "7", "memory_type": "unknown", "key": "k", "value": "v"},
        )
    assert bad_type.status_code == 400
    assert bad_type.json()["success"] is False
    assert bad_type.json()["error_code"] == "schema_validation_failed"
    orchestrator.assert_not_called()

    bad_status = misc_client.get("/memory/v2", params={"user_id": "7", "status": "unknown"})
    assert bad_status.status_code == 400
    assert bad_status.json()["success"] is False


def test_memory_v2_routes_govern_blocked_source(approved_memory_client) -> None:
    created = approved_memory_client.post(
        "/memory/v2/candidates",
        json={
            "user_id": "7",
            "memory_type": "preference",
            "key": "favorite_customer",
            "value": "污染客户",
            "confidence": 0.95,
            "source": "llm_guess",
        },
        headers={"Idempotency-Key": "phase1-blocked-memory-propose"},
    )
    assert created.status_code == 200, created.text
    candidate = created.json()["candidate"]
    assert candidate["status"] == "rejected"
    assert candidate["source_policy"] == "blocked"
    assert candidate["source_trust"] == "blocked"
    assert "blocked_source" in candidate["governance_flags"]
    assert candidate["confidence"] == 0.0

    confirm = approved_memory_client.post(
        f"/memory/v2/{candidate['memory_id']}/confirm",
        json={"user_id": "7"},
        headers={"Idempotency-Key": "phase1-blocked-memory-confirm"},
    )
    assert confirm.status_code == 202, confirm.text
    confirmation = confirm.json()
    assert confirmation["success"] is False
    assert confirmation["agent_status"] == "blocked"
    run = approved_memory_client.repository.get(confirmation["run_id"])
    assert run.tool_calls[0].output["message"] == "记忆已拒绝，不能确认"
    assert confirmation["outcome"] == "unknown"
    assert confirmation["retryable"] is False
    assert confirmation["reconciliation_required"] is True

    summary = approved_memory_client.get("/memory/v2/summary", params={"user_id": "7"}).json()
    assert summary["summary"]["by_status"]["rejected"] == 1
    assert summary["summary"]["by_source_policy"]["blocked"] == 1
    assert "污染客户" not in summary["planner_context"]


@patch("app.infrastructure.db.sync_engine.switch_to_test_mode")
@patch("app.infrastructure.db.sync_engine.get_db_status")
@patch("app.infrastructure.db.sync_engine.resolve_mode", return_value="production")
def test_system_test_db_enable(
    mock_mode: MagicMock,
    mock_status: MagicMock,
    mock_switch: MagicMock,
    misc_client: TestClient,
    trusted_actor,
) -> None:
    mock_switch.return_value = {"success": True}
    mock_status.return_value = {"mode": "test", "current_db_name": "test.db"}
    r = misc_client.post(
        "/system/test-db/enable",
        json={"enabled": True},
        headers=trusted_actor(role="admin", tier="admin").headers,
    )
    assert r.status_code == 200
    assert r.json()["success"] is True


# ---------------------------------------------------------------------------
# Product compat routes
# ---------------------------------------------------------------------------


@pytest.fixture
def product_compat_client() -> TestClient:
    from app.fastapi_routes.domains.product import catalog_routes as compat_routes

    return _route_client(compat_routes.router)


@patch("app.bootstrap.get_products_service")
def test_product_compat_list(mock_get: MagicMock, product_compat_client: TestClient) -> None:
    mock_get.return_value.get_products.return_value = {"success": True, "data": []}
    r = product_compat_client.get("/products/list")
    assert r.status_code == 200


@patch("app.bootstrap.get_products_service")
def test_product_compat_units(mock_get: MagicMock, product_compat_client: TestClient) -> None:
    mock_get.return_value.get_product_names.return_value = {"success": True, "data": ["A"]}
    r = product_compat_client.get("/products/units")
    assert r.status_code == 200


# ---------------------------------------------------------------------------
# Customer routes (extended, ERP facade disabled)
# ---------------------------------------------------------------------------


@pytest.fixture
def customer_client() -> TestClient:
    from app.fastapi_routes.domains.customer import routes as customer_routes

    return _route_client(customer_routes.router)


@patch("app.mod_sdk.erp_customers_facade.is_erp_customers_via_service_enabled", return_value=False)
@patch("app.fastapi_routes.domains.customer.customer_routes._customer_find_by_id")
def test_customers_get_by_id(
    mock_find: MagicMock, _mock_erp: MagicMock, customer_client: TestClient
) -> None:
    mock_find.return_value = {"id": 3, "name": "乙公司", "unit_name": "乙公司"}
    r = customer_client.get("/customers/3")
    assert r.status_code == 200
    assert r.json()["success"] is True


@patch("app.mod_sdk.erp_customers_facade.is_erp_customers_via_service_enabled", return_value=False)
def test_customers_post_missing_name(
    _mock_erp: MagicMock, customer_client: TestClient, trusted_actor, monkeypatch
) -> None:
    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "enterprise")
    customer_client.headers.update(trusted_actor(role="admin").headers)
    r = customer_client.post("/customers", json={})
    assert r.status_code == 400


@pytest.fixture
def local_agent_repo(agent_repo, local_tools, monkeypatch, tmp_path):
    monkeypatch.setenv("XCAGI_TOOL_IDEMPOTENCY_PATH", str(tmp_path / "claims.sqlite"))
    monkeypatch.setenv("MODEL_USAGE_LEDGER_PATH", str(tmp_path / "usage.json"))
    monkeypatch.setenv("MODEL_USAGE_WALLET_BACKEND", "audit")
    monkeypatch.delenv("MODEL_USAGE_WALLET_REQUIRED", raising=False)
    return agent_repo


@patch("app.mod_sdk.erp_customers_facade.is_erp_customers_via_service_enabled", return_value=False)
def test_customers_post_ok(
    _mock_erp: MagicMock, customer_client: TestClient, local_agent_repo, trusted_actor, monkeypatch
) -> None:
    from app.application.customer_app_service import CustomerApplicationService

    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "enterprise")
    actor = trusted_actor(role="admin")
    monkeypatch.setattr("app.db.SessionLocal", actor.factory)
    monkeypatch.setattr("app.db.session.SessionLocal", actor.factory)
    monkeypatch.setattr("app.application.customer_app_service.get_customers_session", actor.factory)
    monkeypatch.setattr("app.application.get_customer_app_service", CustomerApplicationService)
    client = ApprovedCapabilityClient(customer_client, local_agent_repo, actor)
    body = {"name": "丙公司", "contact_person": "李"}
    headers = {"Idempotency-Key": "phase1-customer-create"}
    r = client.post("/customers", json=body, headers=headers)
    assert r.status_code == 200, r.text
    payload = r.json()
    repeated = customer_client.post("/customers", json=body, headers=headers)
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()["run_id"] == payload["run_id"]
    assert payload["success"] is True, payload
    assert payload["data"]["customer_name"] == "丙公司"
    assert payload["data"]["contact_person"] == "李"
    run = local_agent_repo.get(payload["run_id"])
    assert run is not None and run.status == "completed"
    assert len(run.tool_calls) == 1
    assert run.tool_calls[0].metadata["verification"]["accepted"] is True
    with actor.factory() as db:
        rows = (
            db.connection()
            .exec_driver_sql(
                "SELECT id, tenant_id, unit_name, contact_person FROM purchase_units LIMIT 2"
            )
            .fetchmany(2)
        )
    assert rows == [(payload["data"]["id"], actor.tenant_id, "丙公司", "李")]


# ---------------------------------------------------------------------------
# System routes (extended)
# ---------------------------------------------------------------------------


@pytest.fixture
def system_client(trusted_actor) -> TestClient:
    from app.fastapi_routes.domains.system import routes as system_routes

    return _route_client(system_routes.router, headers=trusted_actor(role="admin").headers)


@patch("app.application.facades.session_facade.get_system_service")
def test_system_health_and_version(mock_get: MagicMock, system_client: TestClient) -> None:
    mock_get.return_value.get_system_info.return_value = {"version": "10.0.0"}
    r = system_client.get("/api/system/info")
    assert r.status_code == 200
    assert r.json()["data"]["version"] == "10.0.0"


@patch("app.application.facades.session_facade.get_database_service")
def test_database_backup_create(
    mock_get: MagicMock, system_client: TestClient, local_agent_repo, trusted_actor, tmp_path
) -> None:
    backup_path = tmp_path / "backup.sql"
    mock_get.return_value.backup_database.return_value = {
        "success": True,
        "data": {"path": str(backup_path)},
    }
    client = ApprovedCapabilityClient(system_client, local_agent_repo, trusted_actor(role="admin"))
    headers = {"Idempotency-Key": "phase1-database-backup"}
    r = client.post("/api/database/backup", headers=headers)
    # A mock dispatch receipt cannot prove that a backup file exists.
    assert r.status_code == 202, r.text
    payload = r.json()
    assert payload["success"] is False
    assert payload["reconciliation_required"] is True and payload["retryable"] is False
    assert "data" not in payload
    repeated = system_client.post("/api/database/backup", headers=headers)
    assert repeated.status_code == 202, repeated.text
    assert repeated.json()["run_id"] == payload["run_id"]
    mock_get.return_value.backup_database.assert_called_once()
    run = local_agent_repo.get(payload["run_id"])
    assert run is not None and run.status == "blocked"
    assert len(run.tool_calls) == 1 and run.steps[0].attempt_count == 1
    assert run.tool_calls[0].output["success"] is True
    assert run.tool_calls[0].output["data"]["path"] == str(backup_path)
    verification = run.tool_calls[0].metadata["verification"]
    assert verification["code"] == "result_verifier_unavailable"
    assert verification["accepted"] is False
    assert not backup_path.exists()
    assert not {"tool.completed", "run.completed"} & {e.event_type for e in run.events}
