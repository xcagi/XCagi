"""One original contact and work order through XiaoX, two employee workers and XiaoC.

SQL, business routes, authentication and employee implementations are real. The
upstream XiaoX SDK/model and network transport between apps run in test fixtures.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.fixtures.xiaox_http_runtime import dynamic_chat_runtime as dynamic_chat_runtime
from tests.fixtures.xiaox_http_runtime import fixture_goal_review
from tests.fixtures.xiaox_http_runtime import runtime_entry as runtime_entry
from tests.test_application.test_admin_duty_dispatch import _platform_account, drain_original


def _ok(response):
    assert response.status_code == 200, (response.status_code, response.text)
    return response.json()


def test_one_original_order_from_contact_to_desktop(dynamic_chat_runtime, tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[3]
    monkeypatch.syspath_prepend(str(root / "成都修茈科技有限公司" / "MODstore_deploy"))
    monkeypatch.setenv("MODSTORE_DB_PATH", str(tmp_path / "solution-market.sqlite"))
    monkeypatch.setenv("MODSTORE_PYTEST_USE_SQLITE", "1")
    monkeypatch.setenv("MODSTORE_JWT_SECRET", "solution-integration-test-only-local-signing-key")
    monkeypatch.setenv("XCAGI_MARKET_INTERNAL_API_KEY", "local-solution-integration")
    monkeypatch.setenv("MODSTORE_INTERNAL_API_KEY", "local-solution-integration")
    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "personal")

    from modstore_server import enterprise_solution_api, market_auth_api, models
    from modstore_server.api.csrf import CSRFMiddleware
    from modstore_server.api.health import router as health_router
    from modstore_server.auth_service import create_access_token, verified_email_digest
    from modstore_server.db.identity import User as MarketUser

    from app.application.enterprise_solution_handoff import enterprise_solution_plans
    from app.db.models import Tenant, User, UserSession
    from app.fastapi_routes import market_account, workspace_prefs_routes
    from app.fastapi_routes.admin_control import solution_reception as host_api
    from app.utils.time import utc_now_naive

    market_app = FastAPI()
    monkeypatch.delenv("MODSTORE_DISABLE_CSRF", raising=False)
    market_app.add_middleware(CSRFMiddleware)
    market_app.include_router(health_router)
    market_app.include_router(market_auth_api.router, prefix="/api")
    market_app.include_router(enterprise_solution_api.router)
    monkeypatch.setattr(market_auth_api, "_notify_cs_intake_webhook", lambda _payload: None)
    models._engine = models._SessionFactory = None
    models.init_db()
    operator_id, customer_id = 15, 17
    subject = "fixture-company-17"
    with models.get_session_factory()() as db:
        for uid, name in ((operator_id, "approver"), (customer_id, "customer")):
            mailbox = name + "@example.invalid"
            db.add(
                MarketUser(
                    id=uid,
                    username=name,
                    password_hash="fixture-only",
                    email=mailbox,
                    verified_email_sha256=verified_email_digest(mailbox),
                    enterprise_verified_at=datetime.now(UTC),
                    enterprise_subject_id=subject,
                    enterprise_verification_sha256="e" * 64,
                    is_enterprise=True,
                    is_admin=uid == operator_id,
                )
            )
        db.commit()
    customer_token = create_access_token(customer_id, "customer")
    customer = {"Authorization": "Bearer " + customer_token}
    admin = {"Authorization": "Bearer " + create_access_token(operator_id, "approver")}
    state = dynamic_chat_runtime
    _platform_account(state)
    state.review = lambda prompt: fixture_goal_review(prompt, kind="read")
    # Keep the production bridge, CSRF handshake and bearer client. Replace only
    # the socket transport so every request enters the real market ASGI stack.
    transport = httpx.ASGITransport(app=market_app)
    original_client = httpx.AsyncClient

    def local_client(**options):
        return original_client(transport=transport, **options)

    monkeypatch.setattr(
        host_api, "httpx", SimpleNamespace(AsyncClient=local_client, HTTPError=httpx.HTTPError)
    )
    desktop_http = market_account._http_transport()
    monkeypatch.setattr(
        market_account,
        "_http_transport",
        lambda: replace(desktop_http, client=lambda timeout: local_client(timeout=timeout)),
    )
    operator_app = FastAPI()
    operator_app.include_router(host_api.router)
    with (
        TestClient(market_app) as market,
        TestClient(operator_app, headers=state.actor.headers) as operator,
    ):
        _ok(market.get("/api/health"))
        contact = _ok(
            market.post(
                "/api/public/contact",
                headers={"X-CSRF-Token": market.cookies["csrf_token"]},
                json={
                    "name": "验收客户",
                    "email": "customer@example.invalid",
                    "message": "核对同一批入库凭证",
                    "privacy_agreed": True,
                    "source": "solutions",
                    "request_id": str(uuid4()),
                },
            )
        )
        sid, order = contact["id"], contact["work_order_id"]
        assert sid > 0 and order.startswith("WO-")

        selected_task = host_api.selected_task

        def model_action_for_requested_employee(original):
            assert original["work_order_id"] == order
            task = selected_task(original)
            state.actions = [
                {
                    "tool_id": "employee",
                    "action": "execute",
                    "call_id": original["status"],
                    "params": task,
                }
            ]
            return task

        monkeypatch.setattr(host_api, "selected_task", model_action_for_requested_employee)
        advance = f"/local/solution-receptions/{sid}/advance"
        review = {
            "scope": "导入十行入库样例",
            "acceptance": "异常清单可核对",
            "dependencies": "库管提供样例",
        }
        workers = []
        for body, expected in ((None, "awaiting_review"), (review, "assessed")):
            state.receipts.clear()
            ack = _ok(operator.post(advance, json=body))
            parent_id = ack["parent_run_id"]
            assert ack["work_order_id"] == order
            drain_original(state, parent_id, monkeypatch)
            assert state.receipts, state.repository.get(parent_id).final_output
            pending = state.receipts[0]
            assert pending.get("pending_approval")
            child = state.repository.get(pending["run_id"])
            waiting = _ok(operator.post(advance))
            assert waiting["status"] == "awaiting_employee_approval"
            assert waiting["approval_run_id"] == child.run_id
            run_url = f"/api/agent/runs/{child.run_id}"
            approval = _ok(state.client.get(run_url))["approval"]
            assert approval["step_id"] == waiting["approval_step_id"]
            decision = state.client.post(
                run_url + "/continue", json={"approval_grant": approval["grant"]}
            )
            assert decision.status_code in (200, 202), decision.text
            completed = drain_original(state, child.run_id, monkeypatch)
            assert completed.tool_calls[0].metadata["verification"]["accepted"]
            workers.append(child.run_id)
            stage = _ok(operator.post(advance))
            assert stage["status"] == expected and stage["work_order_id"] == order
        assert len(set(workers)) == 2
        base = "/api/enterprise-solutions"
        management = f"{base}/admin/{sid}"
        reception = _ok(market.get(management, headers=admin))["reception"]
        assert [reception["customer_service_run_id"], reception["partner_run_id"]] == workers
        assert reception["review"] == review and review["scope"] in reception["assessment"]
        summary = "入库凭证核对试点"
        terms = {
            "approved": True,
            "market_user_id": customer_id,
            "enterprise_subject_id": subject,
            "summary": summary,
            "delivery_scope": reception["review"]["scope"],
        }
        plan = _ok(market.post(management + "/approve", headers=admin, json=terms))["plan"]
        assert plan["work_order_no"] == order
        _ok(market.post(management + "/invite", headers=admin))
        (offer,) = _ok(market.get(base + "/offers", headers=customer))["plans"]
        code = _ok(
            market.post(
                f"{base}/{sid}/accept",
                headers=customer,
                json={"accepted": True, "approval_digest": offer["approval_digest"]},
            )
        )["code"]

        monkeypatch.setenv("XCAGI_PRODUCT_SKU", "enterprise")
        monkeypatch.setattr("app.application.desktop_admin_gate.is_desktop_runtime", lambda: True)
        session_id = uuid4().hex
        uid, tenant = 77, 431
        with state.actor.factory.begin() as db:
            db.add(
                User(
                    id=uid,
                    username="desktop-owner",
                    password="unused",
                    tier="enterprise",
                    market_user_id=customer_id,
                    tenant_id=tenant,
                    account_tier="pro",
                )
            )
            db.flush()
            db.add(Tenant(id=tenant, code="solution-workspace", owner_user_id=uid))
            db.add(
                UserSession(
                    session_id=session_id,
                    user_id=uid,
                    tenant_id=tenant,
                    market_user_id=customer_id,
                    market_access_token=customer_token,
                    market_is_enterprise=True,
                    expires_at=utc_now_naive() + timedelta(hours=1),
                )
            )

        redeemed = asyncio.run(enterprise_solution_plans(uid, session_id, invitation=code))
        desktop_app = FastAPI()
        desktop_app.include_router(workspace_prefs_routes.router)
        with TestClient(desktop_app) as desktop:
            recovered = _ok(
                desktop.get(
                    "/api/workspace/enterprise-solutions", headers={"X-Session-ID": session_id}
                )
            )["plans"]
        assert (
            redeemed
            == recovered
            == [
                {
                    "work_order_no": order,
                    "summary": summary,
                    "delivery_scope": review["scope"],
                    "pricing_status": "pending_quote",
                }
            ]
        )
