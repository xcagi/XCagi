"""Exercise FMS through the installed package, with real sessions and business records."""

import json
import subprocess
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.application.agent_orchestrator import AgentOrchestrator, InMemoryAgentRunRepository
from app.application.agent_orchestrator.approval_grant import (
    ApprovalGrantError,
    consume_approval_grant,
    issue_approval_grant,
)
from app.db.models import FinancialTransaction, PurchaseOrder, Supplier
from app.db.models.user import Session as LoginSession
from app.enterprise.mod_entitlements import request_entitlement_scope, set_session_entitlements
from app.fastapi_routes.domains.agent.route_support import authenticated_runtime_context
from app.fastapi_routes.mods_routes import get_mods_router
from app.infrastructure.auth.agent_principal import require_agent_principal
from app.infrastructure.mods import mod_manager
from app.infrastructure.mods.install_receipts import read_verified_install
from app.infrastructure.mods.package import ModPackage
from app.infrastructure.mods.registry import ModRegistry
from app.infrastructure.tenant_scope import owned_tenant_scope
from app.mod_sdk.host_profile import get_protected_client_mod_ids
from app.mod_sdk.industry_baseline import (
    build_industry_baseline_plan,
    is_new_industry_choice_allowed,
    load_industry_baseline_document,
)
from app.mod_sdk.industry_seed import open_industry_seed_mod_ids, seed_industry_mod
from tests.fixtures.backend_ci_isolation import trusted_actors_on_engine
from tests.fixtures.task_admission import admission_sessions as admission_sessions

MOD = "xcagi-fms"
BASE = f"/api/mod/{MOD}"
READ = "tool.finance.ledger_query"
WRITE = "tool.finance.create_transaction"


def test_finance_is_an_optional_system_outside_the_industry_seed_pool():
    root = Path(__file__).resolve().parents[1]
    assert MOD in load_industry_baseline_document()["system_mod_ids"]
    assert MOD in get_protected_client_mod_ids()
    assert not is_new_industry_choice_allowed(MOD, None)
    assert MOD not in open_industry_seed_mod_ids()
    assert not seed_industry_mod(MOD)["success"]
    assert MOD not in build_industry_baseline_plan("通用")["required_mod_ids"]
    shipped = subprocess.check_output(
        [sys.executable, root / "scripts/package/read-open-industry-seed-ids.py"]
    )
    assert MOD not in json.loads(shipped)


@pytest.fixture
def trusted_actor(monkeypatch, admission_sessions):
    with admission_sessions() as db:
        engine = db.get_bind()
    yield from trusted_actors_on_engine(engine, monkeypatch)


def grant(actor, products):
    with actor.factory.begin() as db:
        session = db.get(LoginSession, actor.session_row_id)
        session.tenant_id = actor.tenant_id
        session.market_user_id = actor.user_id
        session.entitled_mod_ids_json = json.dumps(products)


@pytest.fixture
def installed_fms(trusted_actor, tmp_path, monkeypatch):
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    root = tmp_path / "mods"
    root.mkdir()
    manager = mod_manager.ModManager(str(root))
    monkeypatch.setattr(mod_manager, "get_mod_manager", lambda: manager)
    monkeypatch.setattr(ModRegistry, "_instance", ModRegistry())
    owner = trusted_actor(
        role="fms-finance", mod_id=MOD, permissions=[READ, WRITE, "approval.workflow"]
    )
    grant(owner, [MOD])
    monkeypatch.setattr("app.db.SessionLocal", owner.factory)
    app = FastAPI()
    app.include_router(get_mods_router())
    key = Ed25519PrivateKey.generate()
    pem = tmp_path / "fms-test.pem"
    pem.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    monkeypatch.setattr(
        "app.infrastructure.mods.trusted_keys.load_trusted_public_keys", lambda: [key.public_key()]
    )
    source = Path(__file__).resolve().parents[1] / "mods" / "system" / MOD
    package = ModPackage(str(source)).create_package(
        str(tmp_path / "packages"), include_signature=True, private_key=str(pem)
    )
    with TestClient(app) as client:
        assert client.get(BASE + "/dashboard", headers=owner.headers).status_code == 404
        with request_entitlement_scope():
            set_session_entitlements(
                market_user_id=owner.user_id,
                market_username="fms-owner",
                entitled_client_mod_ids={MOD},
            )
            ok, detail, _ = manager.install_mod_package(
                package, owner_scope=f"tenant:{owner.tenant_id}"
            )
            assert ok, detail
            assert read_verified_install(MOD)["owner_scope"] == f"tenant:{owner.tenant_id}"
            assert mod_manager._register_single_mod_http_routes(app, manager, MOD)
        try:
            yield client, owner, manager
        finally:
            manager.unload_mod(MOD)


def seed_business(actor, *, receipt, currency, order_amount):
    with owned_tenant_scope(actor.tenant_id), actor.factory.begin() as db:
        db.add(
            FinancialTransaction(
                transaction_type="receipt",
                amount=receipt,
                currency=currency,
                status="completed",
                transaction_date=datetime(2026, 12, 1, 23, 59, 59, 999999),
            )
        )
        db.add(
            FinancialTransaction(
                transaction_type="receivable",
                amount="80.25",
                currency=currency,
                status="pending",
                transaction_date=datetime(2026, 12, 2),
            )
        )
        supplier = Supplier(name=f"供货方-{actor.tenant_id}", code=f"FMS-{actor.tenant_id}")
        db.add(supplier)
        db.flush()
        db.add(
            PurchaseOrder(
                order_no=f"PO-{actor.tenant_id}",
                supplier_id=supplier.id,
                order_date=date(2026, 12, 1),
                total_amount=order_amount,
                paid_amount="10.50",
                status="approved",
            )
        )


def test_tenant_reports_permissions_assets_and_revocation(installed_fms, trusted_actor):
    client, owner, manager = installed_fms
    outsider = trusted_actor(tenant_id=owner.tenant_id + 1, role="fms-finance", mod_id=MOD)
    reader = trusted_actor(
        tenant_id=owner.tenant_id, role="fms-reader", permissions=[READ], mod_id=MOD
    )
    denied = trusted_actor(tenant_id=owner.tenant_id, role="fms-none", permissions=[], mod_id=MOD)
    for actor in (reader, denied, outsider):
        grant(actor, [MOD])
    seed_business(owner, receipt="11.50", currency="USD", order_amount="41.75")
    seed_business(outsider, receipt="999.99", currency="CNY", order_amount="999.00")

    def get(path):
        response = client.get(BASE + path, headers=reader.headers)
        assert response.status_code == 200, response.text
        assert response.json()["success"] is True
        return response.json()

    dashboard = get("/dashboard")
    assert dashboard["permissions"]["create"] is False
    assert dashboard["data"]["manual_by_currency"] == {"USD": {"receipt": 11.5, "payment": 0.0}}
    assert dashboard["data"]["total_payable"] == 31.25
    payables = get("/payables")
    assert payables["total"] == 1
    assert (payables["data"][0]["supplier_name"], payables["data"][0]["outstanding"]) == (
        f"供货方-{owner.tenant_id}",
        31.25,
    )
    receivables = get("/receivables")["data"]
    assert {(row["transaction_type"], row["amount"]) for row in receivables} == {
        ("receivable", 80.25),
        ("receipt", 11.50),
    }
    assert get("/transactions?per_page=1&page=2")["total"] == 2
    one_day = "?start_date=2026-12-01&end_date=2026-12-01"
    assert get("/transactions" + one_day)["total"] == 1
    assert get("/receivables" + one_day + "&status=pending")["total"] == 0
    assert get("/payables" + one_day)["total"] == 1
    empty_period = get("/dashboard?start_date=2026-12-02&end_date=2026-12-02")["data"]
    assert empty_period["manual_by_currency"] == {} and empty_period["total_payable"] == 31.25
    reversed_range = BASE + "/transactions?start_date=2026-12-02&end_date=2026-12-01"
    assert client.get(reversed_range, headers=reader.headers).status_code == 422
    assert manager._backend_entry_modules[MOD].verify_delivery(reader.request)["passed"]
    payload = {"request_id": str(uuid4()), "transaction_type": "receipt", "amount": "1.01"}
    assert (
        client.post(BASE + "/transactions", json=payload, headers=reader.headers).status_code == 403
    )
    for path in ("/dashboard", "/transactions", "/payables", "/receivables"):
        for actor in (outsider, denied):
            assert client.get(BASE + path, headers=actor.headers).status_code == 403
    runtime = client.get(f"/api/mods/runtime/{MOD}", headers=owner.headers)
    assert runtime.status_code == 200, runtime.text
    asset = runtime.json()["data"]["entry_url"]
    assert client.get(asset, headers=owner.headers).status_code == 200
    grant(owner, [])
    assert client.get(asset, headers=owner.headers).status_code == 403
    assert client.get(BASE + "/dashboard", headers=owner.headers).status_code == 403
    assert (
        client.post(BASE + "/transactions", json=payload, headers=owner.headers).status_code == 403
    )
    grant(owner, [MOD])
    assert client.get(BASE + "/dashboard", headers=owner.headers).status_code == 200
    ok, detail = manager.uninstall_mod(MOD)
    assert ok, detail
    assert client.get(BASE + "/transactions", headers=reader.headers).status_code in (403, 404, 409)
    with owned_tenant_scope(owner.tenant_id), owner.factory() as db:
        assert db.query(FinancialTransaction).count() == 2


@pytest.mark.parametrize("revoke_before_approval", [False, True], ids=["approved", "revoked"])
def test_voucher_approval_replay_and_revocation(
    installed_fms, local_tools, monkeypatch, revoke_before_approval
):
    http, actor, _ = installed_fms
    repository = InMemoryAgentRunRepository()
    monkeypatch.setattr(
        "app.application.agent_orchestrator.orchestrator.get_agent_run_repository",
        lambda: repository,
    )
    payload = {
        "request_id": str(uuid4()),
        "transaction_type": "receipt",
        "amount": "12.34",
        "currency": "CNY",
        "status": "completed",
        "description": "FMS signed installation test",
    }
    path = BASE + "/transactions"
    headers = {"X-Session-ID": actor.session_id}
    for invalid in ({"amount": "0.001"}, {"amount": "-1"}, {"tenant_id": 34302}):
        assert http.post(path, json={**payload, **invalid}, headers=headers).status_code == 422
    pending = http.post(path, json=payload, headers=headers)
    assert pending.status_code == 202, pending.text
    assert pending.json()["pending_approval"] is True
    with owned_tenant_scope(actor.tenant_id), actor.factory() as db:
        assert db.query(FinancialTransaction).count() == 0

    run = repository.get(pending.json()["run_id"])
    principal = require_agent_principal(actor.request, x_user_id=None)
    principal_id = principal.user_id
    token = issue_approval_grant(run, principal_id=principal_id)
    claims = consume_approval_grant(token["grant"], run=run, principal_id=principal_id)
    orchestrator = AgentOrchestrator(repository=repository)
    approval = {
        "run_id": run.run_id,
        "approved_by": principal_id,
        "approved_step_id": claims["step_id"],
        "runtime_context": authenticated_runtime_context({}, principal),
        "authenticated_binding": principal.mod_authorization,
        "authenticated_actor_binding": principal.actor_authorization,
        "approval_claims": claims,
    }
    if revoke_before_approval:
        grant(actor, [])
        with pytest.raises(ApprovalGrantError):
            orchestrator.stage_approved_run(**approval)
        assert repository.get(run.run_id).status == "waiting_user"
        with owned_tenant_scope(actor.tenant_id), actor.factory() as db:
            assert db.query(FinancialTransaction).count() == 0
        return
    staged = orchestrator.stage_approved_run(**approval)
    assert staged.status == "queued"
    completed = orchestrator.execute_dispatched_run(run.run_id)
    assert completed.status == "completed", completed.status
    approved = http.post(path, json=payload, headers=headers)
    assert approved.status_code == 200, approved.text
    repeated = http.post(path, json=payload, headers=headers)
    assert repeated.status_code == 200, repeated.text
    assert approved.json()["run_id"] == repeated.json()["run_id"] == pending.json()["run_id"]
    conflict = http.post(path, json={**payload, "amount": "99.99"}, headers=headers)
    assert conflict.status_code == 409, conflict.text
    with owned_tenant_scope(actor.tenant_id), actor.factory() as db:
        row = db.query(FinancialTransaction).one()
        assert (row.amount, row.currency, row.status) == (Decimal("12.34"), "CNY", "completed")
        txn_id = row.id
    transactions = http.get(path, headers=actor.headers).json()
    assert [t["id"] for t in transactions["data"]] == [txn_id]
    assert (
        http.get(BASE + "/dashboard", headers=actor.headers).json()["data"]["manual_receipt"]
        == 12.34
    )
