import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from app.infrastructure.billing import model_usage as ledger
from app.infrastructure.billing import tenant_budget as budget
from app.infrastructure.billing.model_reservation import reserve_model_usage, settle_model_usage


@pytest.fixture(autouse=True)
def isolated_ledger(tmp_path, monkeypatch):
    monkeypatch.setenv("MODEL_USAGE_LEDGER_PATH", str(tmp_path / "usage.json"))
    monkeypatch.setenv("MODEL_USAGE_WALLET_BACKEND", "local")
    monkeypatch.setenv("MODEL_USAGE_WALLET_REQUIRED", "1")
    ledger.set_model_wallet_balance("buyer", 30)


def tool(key, tenant="a", cost=3):
    return ledger.record_tool_usage(
        usage_key=key,
        run_id=key,
        user_id="buyer",
        tool_id="erp",
        action="read",
        call_id=key,
        status="pre_execution",
        source="agent_orchestrator.tool_call",
        cost_units=cost,
        metadata={
            "usage_scope": {"tenant_id": tenant, "task_id": "task-" + key, "employee_id": "clerk"}
        },
    )


def model(key, cost=3):
    return reserve_model_usage(
        usage_key=key,
        user_id="buyer",
        run_id=key,
        provider_id="local",
        model="m",
        token_ceiling=cost * ledger.llm_tokens_per_cost_unit(),
        usage_scope={"tenant_id": "a", "task_id": "task-" + key, "employee_id": "buyer"},
    )


def test_concurrent_model_and_employee_are_bounded_and_refund_once():
    budget.configure_budget("a", "owner", 3, 0)
    gate = Barrier(2)

    def attempt(operation):
        gate.wait(timeout=10)
        try:
            return operation(operation.__name__)["usage_key"]
        except budget.TenantBudgetExceeded:
            return None

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(attempt, (model, tool)))
    assert results.count(None) == 1
    winner = next(key for key in results if key)
    assert ledger.get_model_wallet("buyer")["balance_units"] == 27
    if winner == "tool":
        tool(winner)
        for _ in range(2):
            ledger.refund_tool_usage(usage_key=winner)
    else:
        model(winner)
        for _ in range(2):
            settle_model_usage(
                winner, {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
            )
    assert budget.read_budget("a")["available_units"] == 3
    assert ledger.get_model_wallet("buyer")["balance_units"] == 30
    assert len(ledger.list_model_usage_entries()) == 1
    assert tool("other", "b", 5)["billing_status"] == "debited"
    assert budget.read_budget("a")["available_units"] == 3
    assert budget.read_budget("b")["limit_units"] is None


def test_policy_changes_use_revisions_and_preserve_reconciled_units(tmp_path):
    tool("before", cost=2)
    assert budget.read_budget("a")["revision"] == 0
    first = budget.configure_budget("a", "owner", 4, 0)
    assert budget.configure_budget("a", "owner", 4, 0) == first
    with pytest.raises(budget.BudgetRevisionConflict):
        budget.configure_budget("a", "owner", 8, 0)
    model("after", 4)
    assert budget.read_budget("a")["reserved_units"] == 4
    budget.configure_budget("a", "owner", None, 1)
    tool("paused", cost=4)
    changed = budget.configure_budget("a", "owner", 3, 2)
    assert changed["available_units"] == 0 and changed["reserved_units"] == 4
    settle_model_usage("after", {"prompt_tokens": 1, "completion_tokens": 0, "total_tokens": 1})
    assert budget.read_budget("a")["settled_units"] == 1
    with pytest.raises(budget.TenantBudgetExceeded):
        tool("over")
    exported = tmp_path / "out.json"
    ledger.export_model_usage_ledger(exported)
    assert len(json.loads(exported.read_text())["tenant_budget_revisions"]) == 3
    with pytest.raises(RuntimeError, match="budget-aware"):
        ledger.export_model_usage_ledger(ledger.model_usage_ledger_path(), retire_database=True)


def test_insufficient_wallet_does_not_consume_the_enterprise_allowance():
    budget.configure_budget("a", "owner", 40, 0)
    assert tool("poor", cost=31)["billing_status"] == "insufficient_balance"
    assert budget.read_budget("a")["available_units"] == 40
    assert ledger.get_model_wallet("buyer")["balance_units"] == 30


def test_owner_api_derives_tenant_from_verified_session_and_requires_current_sql_owner(monkeypatch):
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.fastapi_routes import model_payment, rbac

    user = SimpleNamespace(id=4, tenant_id=10, role="enterprise", market_user_id=17)
    meta = {"market_user_id": 17, "market_is_enterprise": True}
    auth = SimpleNamespace(has_permission=lambda u, p: p == "tenant.manage_roles")
    monkeypatch.setattr(rbac, "get_logged_in_user", lambda _: user)
    monkeypatch.setattr(rbac, "session_id_from_request", lambda _: "session")
    monkeypatch.setattr(
        "app.application.session_account_meta.load_session_account_meta", lambda _: meta
    )
    monkeypatch.setattr("app.application.facades.session_facade.get_auth_service", lambda: auth)
    monkeypatch.setattr(
        "app.application.tenant_rbac_policy.owner_permission_for_user", lambda u: u.id == 4
    )
    app = FastAPI()
    app.include_router(model_payment.router)
    client = TestClient(app)
    path = "/api/model-payment/usage/budget"
    payload = {"expected_revision": 0, "limit_units": 2}
    assert client.put(path, json={**payload, "tenant_id": 11}).status_code == 422
    confirmed = client.put(path, json=payload)
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["data"]["tenant_id"] == "10"
    assert client.get(path).json()["data"]["recent_revisions"][0]["authorized_by"] == "4"
    assert client.put(path, json={**payload, "limit_units": 5}).status_code == 409
    user.id = 5
    assert client.put(path, json={"expected_revision": 1, "limit_units": 5}).status_code == 403
    user.id = 4
    meta["impersonating_market_user_id"] = 17
    assert client.get(path).status_code == 403
    assert budget.read_budget("10")["limit_units"] == 2
    assert budget.read_budget("11")["limit_units"] is None


def test_byok_receipt_returns_unused_units_without_charging_either_wallet():
    from types import SimpleNamespace

    from app.infrastructure.billing.model_reservation import record_platform_model_usage

    scope = {"tenant_id": "a", "task_id": "paper", "employee_id": "buyer"}
    route = SimpleNamespace(provider_id="xc", model="xc/m", key_source="byok", config_revision="v1")
    usage = {"prompt_tokens": 200, "completion_tokens": 30, "total_tokens": 230}
    receipt = {
        "schema": "xcmax.responses-billing.v1",
        "provider": "xc",
        "model": "m",
        "key_source": "byok",
        "config_revision": "v1",
        "client_request_id": "r",
        "request_id": "remote",
        "billing_status": "byok",
        "billed": False,
        "charge_amount": "0",
        "usage": {"input_tokens": 200, "output_tokens": 30, "total_tokens": 230},
    }
    budget.configure_budget("a", "owner", 3, 0)
    for _ in range(2):
        budget.reserve_market_model(
            key="platform:r",
            scope=scope,
            run_id="run",
            user_id="buyer",
            provider_id="xc",
            model="xc/m",
            token_ceiling=3 * ledger.llm_tokens_per_cost_unit(),
        )
    assert budget.read_budget("a")["reserved_units"] == 3
    for _ in range(2):
        entry = record_platform_model_usage(
            usage_key="platform:r",
            run_id="run",
            user_id="buyer",
            request_id="r",
            route=route,
            usage=usage,
            receipt=receipt,
            usage_scope=scope,
        )
        assert entry["wallet_backend"] == "audit"
    assert ledger.get_model_wallet("buyer")["balance_units"] == 30
    assert budget.read_budget("a")["available_units"] == 2
    assert budget.read_budget("a")["settled_units"] == 1
