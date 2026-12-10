"""Only the active host may create life bindings or run/recover tasks."""

from types import SimpleNamespace

import pytest

from tests.fixtures.backend_ci_isolation import isolated_login_host_db as isolated_login_host_db
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app import db as host_db
from app.application.tenant_workspace_prefs import (
    WorkspaceIdentityHostRequired,
    workspace_life_identity,
)
from app.db.db_base import Base
from app.db.models import UserPreference
from app.db.models.tenant import Tenant
from app.db.models.user import User
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


def test_peer_can_only_project_the_existing_host_identity(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'host.db'}")
    Base.metadata.create_all(engine)
    session = sessionmaker(engine)
    monkeypatch.setattr(host_db, "HostSessionLocal", session)

    def records():
        with session() as db:
            return dict(
                db.execute(
                    select(UserPreference.preference_key, UserPreference.preference_value)
                ).all()
            )

    try:
        with session.begin() as db:
            db.add(User(id=19, username="owner", password="unused", tier="personal"))
        monkeypatch.setenv("XCAGI_PASSIVE_NODE", "1")
        with pytest.raises(WorkspaceIdentityHostRequired):
            workspace_life_identity(19)
        assert records() == {}

        monkeypatch.setenv("XCAGI_PASSIVE_NODE", "0")
        personal = workspace_life_identity(19)
        original = records()
        monkeypatch.setenv("XCAGI_PASSIVE_NODE", "1")
        assert workspace_life_identity(19) == personal
        with session.begin() as db:
            owner = db.get(User, 19)
            owner.tenant_id, owner.tier = 83, "enterprise"
            db.add(Tenant(id=83, code="enterprise", owner_user_id=19))
            db.add(User(id=20, username="member", password="unused", tenant_id=83, created_by=19))
        with pytest.raises(WorkspaceIdentityHostRequired):
            workspace_life_identity(20)
        assert records() == original

        monkeypatch.setenv("XCAGI_PASSIVE_NODE", "0")
        company = workspace_life_identity(19)
        assert company["life_id"] == personal["life_id"] and company["tenant_id"] == 83
        upgraded = records()
        monkeypatch.setenv("XCAGI_PASSIVE_NODE", "1")
        assert workspace_life_identity(20) == workspace_life_identity(19) == company
        assert records() == upgraded
    finally:
        engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [{}, {"start_queued": True}, {"run_id": "original-run"}])
async def test_peer_rejects_runtime_before_lookup_admission_or_execution(monkeypatch, mode):
    from app.application.agent_runtime import gateway

    monkeypatch.setenv("XCAGI_PASSIVE_NODE", "true")
    monkeypatch.setattr(
        gateway, "get_agent_run_repository", lambda: pytest.fail("opened run store")
    )
    monkeypatch.setattr(gateway, "run_xiaox_agent", lambda **_: pytest.fail("invoked executor"))
    result = await gateway.run_runtime_task_async(
        task="read the report", system_prompt="", runtime_context={}, **mode
    )
    assert result["error_code"] == "desktop_host_required"
    assert result["business_completed"] is False
    assert result["run_id"] == mode.get("run_id", "")


def test_peer_cannot_start_catalog_or_reconcile_durable_work(monkeypatch):
    from app.application.agent_orchestrator import task_dispatcher
    from app.fastapi_app import guarded_catalog

    monkeypatch.setenv("XCAGI_PASSIVE_NODE", "1")
    monkeypatch.setenv("XCAGI_OWNED_SOURCE_PROFILE", "bound")
    monkeypatch.setattr(task_dispatcher, "get_agent_task_dispatcher", lambda: pytest.fail("worker"))
    monkeypatch.setattr(
        task_dispatcher, "reconcile_interrupted_runs", lambda **_: pytest.fail("write")
    )
    with pytest.raises(RuntimeError, match="passive node"):
        guarded_catalog.admit(SimpleNamespace(OWNED_SOURCE_PROFILE="bound"))
    with pytest.raises(RuntimeError, match="passive node"):
        task_dispatcher.start_agent_task_dispatcher()


@pytest.mark.parametrize("credential", ["passive", "cloud", "cloud_refreshed", "legacy_server"])
def test_real_chat_http_entries_reject_peer_before_work(monkeypatch, credential, isolated_login_host_db):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.fastapi_routes import ai_intent
    from app.fastapi_routes.domains.conversation import chat_routes
    from app.fastapi_routes.mobile_extensions.relay_helpers import _relay_mobile_auth_payload
    from app.fastapi_routes.mobile_extensions.routes_employee_chat import (
        EmployeeChatRoutes,
        EmployeeChatRoutesPorts,
    )
    from app.security import mobile_jwt

    identity = {"id": 19, "username": "test-host-user", "role": "enterprise"}
    monkeypatch.setenv("SECRET_KEY", "test-only-signing-key-for-pairing-role")
    monkeypatch.setenv("XCAGI_PASSIVE_NODE", "1" if credential == "passive" else "0")
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "0")
    if credential == "legacy_server":
        tokens = mobile_jwt.issue_mobile_tokens(user_id=19, session_id="mobile-relay-unscoped")
    else:
        tokens = _relay_mobile_auth_payload(identity, {"relay_id": "pairing"})
    if credential == "cloud_refreshed":
        tokens = mobile_jwt.refresh_mobile_access_token(tokens["refresh_token"])
    headers = (
        {} if credential == "passive" else {"Authorization": "Bearer " + tokens["access_token"]}
    )

    def unexpected(*args, **kwargs):
        pytest.fail("peer acquired chat state or invoked a local worker")

    monkeypatch.setattr(chat_routes, "_prepare_compat_chat_body", unexpected)
    monkeypatch.setattr(chat_routes, "execute_compat_chat", unexpected)
    monkeypatch.setattr(chat_routes, "execute_compat_chat_batch", unexpected)
    monkeypatch.setattr(ai_intent, "_dispatch_unified_alias", unexpected)
    employee = EmployeeChatRoutes(
        EmployeeChatRoutesPorts(unexpected, unexpected, unexpected, unexpected, unexpected),
        lambda: SimpleNamespace(id=19),
    )
    app = FastAPI()
    app.include_router(chat_routes.router, prefix="/api")
    app.include_router(ai_intent.router)
    app.include_router(employee.router, prefix="/api/mobile/v1")
    with TestClient(app) as client:
        for url, data in (
            ("/api/ai/chat/stream", {"message": "run"}),
            ("/api/ai/chat", {"message": "run"}),
            ("/api/ai/chat/batch", {"messages": ["run"]}),
            ("/api/ai/chat-unified", {"message": "run"}),
            ("/api/ai/chat-unified/batch", {"messages": ["run"]}),
            ("/api/mobile/v1/employees/report/chat/stream", {"message": "run"}),
        ):
            response = client.post(url, json=data, headers=headers)
            assert response.status_code == 503, (url, response.content)
            assert response.json()["detail"] == "desktop_host_required"


def test_local_and_legacy_desktop_pairing_keep_execution_scope(monkeypatch):
    from app.fastapi_routes.mobile_extensions.relay_helpers import _relay_mobile_auth_payload
    from app.security import mobile_jwt

    monkeypatch.setenv("SECRET_KEY", "test-only-signing-key-for-pairing-role")
    identity = {"id": 3, "username": "bound"}
    local = _relay_mobile_auth_payload(identity)
    cloud = _relay_mobile_auth_payload(identity, {"relay_id": "test"})
    legacy = mobile_jwt.issue_mobile_tokens(user_id=3, session_id="mobile-relay-old")
    for desktop in ("0", "1"):
        monkeypatch.setenv("XCAGI_DESKTOP_MODE", desktop)
        for data, blocked in ((local, False), (cloud, True), (legacy, desktop != "1")):
            assert (
                mobile_jwt.mobile_bearer_requires_desktop("Bearer " + data["access_token"])
                is blocked
            )


def test_company_release_requires_live_platform_actor_for_login_and_recovery(
    trusted_actor, monkeypatch
):
    from fastapi import HTTPException

    from app import node_role
    from app.application.agent_orchestrator import InMemoryAgentRunRepository
    from app.application.agent_orchestrator.run_models import AgentRun
    from app.application.agent_orchestrator.task_dispatcher import AgentTaskDispatcher
    from app.application.agent_orchestrator.task_execution_repository import (
        InMemoryTaskExecutionRepository,
    )
    from app.application.agent_runtime.goal_admission import trusted_runtime_context
    from app.db.models.user import Session as UserSession
    from app.fastapi_routes._route_helpers import require_execution_host
    from app.fastapi_routes.domains.agent.route_support import authenticated_runtime_context
    from app.infrastructure.auth.agent_principal import require_agent_principal
    from app.infrastructure.xiaox.binding import XiaoxBindingError

    monkeypatch.setattr(node_role, "company_platform_host", lambda: True)
    customer = trusted_actor(tenant_id=None, tier="personal")
    with pytest.raises(HTTPException) as denied:
        require_execution_host(customer.request)
    assert denied.value.status_code == 503
    with pytest.raises(XiaoxBindingError, match="主运行电脑"):
        trusted_runtime_context(customer.context)
    with pytest.raises(WorkspaceIdentityHostRequired):
        workspace_life_identity(customer.user_id)

    administrator = trusted_actor(role="admin", tier="admin", tenant_id=None)
    with administrator.factory.begin() as db:
        session = db.get(UserSession, administrator.session_row_id)
        session.account_kind, session.market_is_admin = "admin", True
    principal = require_agent_principal(administrator.request, x_user_id=None)
    admin_context = authenticated_runtime_context({}, principal)
    require_execution_host(administrator.request)
    assert workspace_life_identity(administrator.user_id) is None

    # The old queue did not persist a host-role check. Re-read the original SQL
    # session at claim time, before either a model or a legacy business step.
    def recovered(context, expected_to_execute):
        run = AgentRun(user_id=context["user_id"], message="original", status="queued")
        run.metadata["runtime_context"] = dict(context)
        repo = InMemoryAgentRunRepository()
        queue = InMemoryTaskExecutionRepository()
        repo.save(run)
        queue.enqueue(run)
        claim = queue.claim("recovered-worker", lease_seconds=30)
        calls = []

        def execute(run_id, *, recovered):
            calls.append(run_id)
            run.status = "paused"
            return run

        worker = AgentTaskDispatcher(
            execution_repository=queue,
            run_repository=repo,
            orchestrator_factory=lambda _: SimpleNamespace(execute_dispatched_run=execute),
        )
        worker._execute_claim(claim, "recovered-worker")
        assert calls == ([run.run_id] if expected_to_execute else [])
        result = queue.get(run.run_id)
        assert result.state == ("paused" if expected_to_execute else "blocked")
        if not expected_to_execute:
            assert result.last_error_code == "desktop_host_required"

    recovered(customer.context, False)
    recovered(admin_context, True)
    with administrator.factory.begin() as db:
        db.get(UserSession, administrator.session_row_id).impersonating_market_user_id = 42
    with pytest.raises(HTTPException) as denied:
        require_execution_host(administrator.request)
    assert denied.value.status_code == 503
    recovered(admin_context, False)


def test_deployment_role_reads_installed_release_only(tmp_path, monkeypatch):
    import json

    from app import node_role

    package = tmp_path / "fhd" / "app"
    package.mkdir(parents=True)
    monkeypatch.setattr(node_role, "__file__", str(package / "node_role.py"))
    monkeypatch.delenv("XCAGI_OWNED_SOURCE_PROFILE", raising=False)
    monkeypatch.setenv("XCAGI_ENV", "production")
    monkeypatch.setenv("FHD_DEPLOY_ROOT", str(tmp_path / "unrelated"))
    manifest = package.parent / ".build-identity.json"
    try:
        node_role._company_platform_release.cache_clear()
        assert not node_role.company_platform_host()
        manifest.write_text(json.dumps({"host_role": "company_platform"}), encoding="utf-8")
        node_role._company_platform_release.cache_clear()
        assert node_role.company_platform_host()

        from app.desktop_runtime import database_generation_registry as registry

        monkeypatch.setenv("XCAGI_OWNED_SOURCE_PROFILE", "guarded-host-v1")
        monkeypatch.setattr(registry, "_owned_profile", None)
        assert node_role.company_platform_host()  # setting the flag alone grants nothing
        monkeypatch.setattr(registry, "require_owned_source_profile", lambda: None)
        assert not node_role.company_platform_host()
    finally:
        node_role._company_platform_release.cache_clear()
