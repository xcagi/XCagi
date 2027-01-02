"""Two isolated businesses; no network, external delivery, payment or model."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from modstore_server import customer_value_payment_source, strategy_planner, task_router
from modstore_server import strategic_portfolio as ledger
from modstore_server import strategic_portfolio_runtime as runtime
from modstore_server.db.identity import User
from modstore_server.strategic_execution_contract import execution_payload
from modstore_server.strategic_execution_receipts import evaluate_execution_receipt
from tests.test_strategic_execution_contract import csv_employee as csv_employee
from tests.test_strategic_execution_receipts import native_receipt
from tests.test_strategic_portfolio import database as database
from tests.test_strategic_portfolio import limits, opportunity
from tests.test_strategic_portfolio_api import BASE
from tests.test_strategic_portfolio_api import api as api

ROOT = BASE + "/portfolios"


def plan(client, rows, **caps):
    response = client.post(
        ROOT,
        json=dict(
            goal="Virtual operating objective",
            period="offline",
            limits=limits(**caps),
            opportunities=rows,
            idempotency_key="original",
        ),
    )
    assert response.status_code == 200, response.text
    decision = response.json()["decision"]
    url = ROOT + "/" + decision["decision_id"]
    sha = decision["decision_payload"]["proposal_sha256"]
    assert client.post(url + "/approve", json={"expected_proposal_sha256": sha}).status_code == 200
    assert client.post(url + "/plan").status_code == 200
    return url


@pytest.fixture
def discovery(api, monkeypatch):
    client, _ = api
    monkeypatch.setattr(
        customer_value_payment_source, "load_authoritative_payment_orders", lambda _: {}
    )
    monkeypatch.setattr(
        strategy_planner, "collect_context", lambda: dict(assets={}, repo={}, domains={})
    )
    monkeypatch.setattr(
        task_router,
        "_load_all_employee_profiles",
        lambda: [dict(id="virtual-writer"), dict(id="virtual-checker")],
    )
    context = {}
    features = [
        dict(
            title=step,
            step_id=step,
            employee_id=role,
            depends_on=deps,
            hypothesis="Test a virtual report",
            expected_value=4,
            effort=1,
            metric_id="slo_availability",
            direction="max",
            threshold=0.9,
            window_days=1,
            kill_criteria=["no improvement"],
        )
        for step, role, deps in (
            ("verify", "virtual-checker", ["build"]),
            ("build", "virtual-writer", []),
        )
    ]

    def offline_candidates(observed):
        context.update(observed)
        return features

    monkeypatch.setattr(strategy_planner, "fallback_candidates", offline_candidates)

    def discover():
        response = client.post(
            ROOT + "/discover", json=dict(goal="Virtual workflow", limits=limits(), use_llm=False)
        )
        assert response.status_code == 200, response.text
        return response.json()["opportunities"]

    return features, discover, context


@pytest.mark.parametrize("owner", [7, 8])
def test_isolated_original_chain(api, database, discovery, owner, monkeypatch):
    client, identity = api
    if owner != 7:
        with database.begin() as session:
            session.add(User(id=owner, username="other", password_hash="unused", is_admin=True))
        identity["user"] = SimpleNamespace(id=owner, username="other", is_admin=True)
    assert client.get(ROOT).json()["items"] == []
    _, discover, _ = discovery
    rows = discover()
    by_title = {row["title"]: row for row in rows}
    first = by_title["build"]["opportunity_id"]
    assert by_title["verify"]["depends_on"] == [first]
    for resource in ("tokens", "cost_cents", "compute_seconds"):
        assert 0 < sum(row[resource] for row in rows) <= limits()[resource]
    assert all(row["hypothesis"]["kill_criteria"] for row in rows)
    url = plan(client, rows)
    calls = []

    def employee(task):
        payload = execution_payload(task)
        assert task["owner_user_id"] == owner
        assert f"/{owner}" in payload["workspace_root"]
        calls.append((task["employee_id"], payload))
        return dict(ok=True, status="completed", summary="untrusted business prose")

    monkeypatch.setattr(runtime, "_execute", employee)
    for count in (1, 1, 0):
        assert client.post(url + "/run").json()["processed"] == count
    assert [item[0] for item in calls] == ["virtual-writer", "virtual-checker"]
    (predecessor,) = calls[1][1]["strategic_dependency_receipts"]
    assert predecessor["opportunity_id"] == first and "untrusted" not in str(predecessor)
    assert predecessor["result_sha256"] == client.get(url).json()["tasks"][first]["result_sha256"]
    identity["user"] = SimpleNamespace(id=15 - owner, username="foreign", is_admin=True)
    assert client.get(url).status_code == 404


def test_no_role_substitution_or_detached_child(discovery):
    features, discover, _ = discovery
    features[1]["employee_id"] = "absent"
    assert discover() == []
    features[1].update(employee_id="virtual-writer", depends_on=["verify"])
    assert discover() == []


def test_unsupported_handler_cannot_enter_plan(discovery, monkeypatch):
    from modstore_server import employee_runtime

    _, discover, _ = discovery
    monkeypatch.setattr(employee_runtime, "EXECUTOR_ACTION_HANDLERS", {})
    assert discover() == []


def test_stall_reports_original_without_redispatch(api, database, discovery, monkeypatch):
    from modstore_server import strategic_portfolio_scheduler as scheduler
    from modstore_server.db.strategic import StrategicActionItem

    monkeypatch.setattr(scheduler, "get_session_factory", lambda: database)
    client, _ = api
    _, discover, context = discovery
    url = plan(client, [opportunity(employee_id="virtual-writer")])
    key = url.split("/")[-1]
    runtime._claim(key, 7)
    ledger.mutate_portfolio(
        key,
        lambda r, p, s, db: s["tasks"]["a"].update(
            deadline=(datetime.now(UTC) - timedelta(minutes=1)).isoformat()
        ),
    )
    monkeypatch.setattr(runtime, "_execute", lambda *_: pytest.fail("no replay"))
    (result,) = scheduler.tick()["results"]
    assert result["execution"]["processed"] == 0
    with database() as session:
        action = session.query(StrategicActionItem).filter_by(decision_id=key).one()
        assert (action.status, action.assigned_to) == ("blocked", "virtual-writer")
        assert action.block_reason == "execution_outcome_unknown_after_deadline"
    scheduler.tick()
    discover()
    (review,) = context["operating_reviews"]
    assert review["employee_id"] == "virtual-writer" and review["decision_id"] == key
    assert review["requires_reconciliation"] and "lease_token" not in str(review)
    assert client.post(url + "/run").status_code == 409


def test_help_is_not_a_completed_handler(api, discovery, monkeypatch):
    client, _ = api
    _, discover, context = discovery
    url = plan(client, [opportunity(employee_id="virtual-writer")])
    receipt = native_receipt()
    receipt["employee_id"] = "virtual-writer"
    receipt["result"]["outputs"] = [
        dict(handler="direct_python", ok=True, output={"status": "needs_help", "text": "untrusted"})
    ]
    monkeypatch.setattr(runtime, "_execute", lambda *_: receipt)
    saved = client.post(url + "/run").json()["tasks"]["a"]
    assert saved["status"] == "unknown"
    discover()
    (review,) = context["operating_reviews"]
    assert review["reason"] == "employee_help_requested" and "untrusted" not in str(review)
    assert review["receipt_sha256"] == saved["result_sha256"]


@pytest.mark.parametrize(
    "status", ["queued", "clicked", "pending_approval", "rollback_pending", "failed"]
)
def test_nonterminal_handler_does_not_complete(status):
    receipt = native_receipt()
    receipt["result"]["outputs"] = [
        dict(handler="direct_python", ok=True, output={"status": status})
    ]
    assert evaluate_execution_receipt(receipt).status != "completed"


def test_review_uses_order_costs_and_waits_for_missing_lines(api, monkeypatch):
    client, _ = api
    url = plan(client, [opportunity()], observation_hours=1, stop_loss_cents=100)
    key = url.split("/")[-1]
    task = runtime._claim(key, 7)
    runtime._finish(task, {"ok": True, "status": "completed"}, 1)
    ledger.mutate_portfolio(
        key,
        lambda r, p, s, db: s.update(
            started_at=(datetime.now(UTC) - timedelta(hours=2)).isoformat()
        ),
    )
    # Arithmetic input only; no payment, delivery or acceptance ledger is populated.
    row = dict(
        order_ref="x",
        payment_ref="y",
        revenue_cents=100,
        model_cost_cents=0,
        delivery_cost_cents=80,
        acquisition_cost_cents=None,
        missing_costs=["acquisition"],
        contribution_cents=None,
    )
    monkeypatch.setattr(
        runtime,
        "_business_outcome",
        lambda _: dict(
            status="verified", revenue_cents=100, paid_order_count=1, order_accounting=[row]
        ),
    )
    report = client.post(url + "/review").json()
    assert report["decision"] == "wait_for_measurement" and report["attributed_roi_bps"] is None
    row.update(acquisition_cost_cents=1, missing_costs=[], settlement_scope_verified=False)
    assert client.post(url + "/review").json()["decision"] == "wait_for_measurement"
    row.update(settlement_scope_verified=True, adjustment_result={"status": "missed"})
    assert client.post(url + "/review").json()["decision"] == "wait_for_measurement"
    row["cost_refs"] = {"delivery":"a", "acquisition":"b", "model":"c"}
    assert client.post(url + "/review").json()["decision"] == "review_adjustment"
    row.update(
        acquisition_cost_cents=45,
        missing_costs=[],
        contribution_cents=-25,
        settlement_scope_verified=True,
    )
    report = client.post(url + "/review").json()
    assert report["decision"] == "stop" and report["attributed_roi_bps"] == -2000
    assert report["contribution_cents"] == -25 and report["operating_cost_cents"] == 125


@pytest.mark.parametrize("owner", [7, 19])
def test_two_clean_workspaces_execute_real_catalog_package(api, database, csv_employee, owner):
    client, identity = api
    workspace = csv_employee["workspace"].parent / str(owner)
    if owner != 7:
        with database.begin() as session:
            session.add(User(id=owner, username="second", password_hash="unused", is_admin=True))
        identity["user"] = SimpleNamespace(id=owner, username="second", is_admin=True)
        (workspace / "inputs").mkdir(parents=True)
        (workspace / "inputs/orders.json").write_text(
            json.dumps(
                {"columns": ["order", "quantity"], "rows": [{"order": "B-19", "quantity": "5"}]}
            )
        )
    assert not (workspace / "outputs").exists() and client.get(ROOT).json()["items"] == []
    row = opportunity(
        employee_id=csv_employee["employee"], input_data={"file_path": "inputs/orders.json"}
    )
    follow = opportunity(
        "b",
        employee_id=row["employee_id"],
        depends_on=["a"],
        input_data={"file_path": "inputs/orders.json", "output_relpath": "outputs/next.csv"},
    )
    url = plan(client, [row, follow])
    result = client.post(url + "/run").json()
    assert result["processed"] == 1 and result["tasks"]["a"]["status"] == "completed", result
    receipt = result["tasks"]["a"]["execution_receipt"]
    assert receipt["result"]["verification"]["passed"]
    assert "delivered_artifacts" not in receipt
    (artifact,) = receipt["result"]["outputs"][0]["output"]["artifacts"]
    data = (workspace / artifact["path"]).read_bytes()
    assert hashlib.sha256(data).hexdigest() == artifact["artifact_sha256"]
    assert (b"A-7" in data, b"B-19" in data) == (owner == 7, owner == 19)
    next_task = client.post(url + "/run").json()["tasks"]["b"]
    assert next_task["status"] == "completed"
    (link,) = next_task["dependency_handoff"]
    assert link["artifact_receipts"] == [
        {"artifact_sha256": artifact["artifact_sha256"], "size_bytes": len(data)}
    ]
    assert (workspace / "outputs/next.csv").read_bytes() == data
    assert client.post(url + "/run").json()["processed"] == 0
    identity["user"].is_admin = False
    assert client.post(url + "/run").status_code == 403


def test_action_deadline_cannot_outlive_approval(api):
    client, _ = api
    expiry = (datetime.now(UTC) + timedelta(seconds=45)).isoformat()
    url = plan(client, [opportunity()], expires_at=expiry)
    assert runtime._claim(url.split("/")[-1], 7)["deadline"] == expiry


def test_timeout_with_handler_failure_is_uncertain():
    receipt = native_receipt()
    receipt["result"]["outputs"] = [
        dict(handler="direct_python", ok=False, output={"status": "timeout"})
    ]
    assert evaluate_execution_receipt(receipt).status == "unknown"


def test_changed_tasks_cannot_trigger_reallocation(api, monkeypatch):
    client, _ = api
    url = plan(client, [opportunity()])
    key = url.split("/")[-1]
    task = runtime._claim(key, 7)

    def observe(_):
        runtime._finish(task, {"ok": True, "status": "completed"}, 1)
        return {"status": "verified", "revenue_cents": 0}

    monkeypatch.setattr(runtime, "_business_outcome", observe)
    assert client.post(url + "/review").status_code == 409
    assert not client.get(url).json().get("reviews")


def test_positive_revenue_needs_complete_unique_orders():
    outcome = dict(status="verified", revenue_cents=200, paid_order_count=2)
    assert runtime._operating_cost(outcome, 9) is None
    row = dict(
        order_ref="x",
        payment_ref="y",
        revenue_cents=100,
        model_cost_cents=4,
        delivery_cost_cents=10,
        acquisition_cost_cents=6,
        missing_costs=[],
    )
    other = dict(row, order_ref="z")
    outcome["order_accounting"] = [row, other]
    assert runtime._operating_cost(outcome, 9) is None
    other["payment_ref"] = "p"
    assert runtime._operating_cost(outcome, 9) is None  # pre-verification legacy record
    for order in outcome["order_accounting"]:
        order.update(settlement_scope_verified=True, cost_refs={"delivery":"a", "acquisition":"b", "model":"c"})
    assert runtime._operating_cost(outcome, 9) == 41
    other["model_cost_cents"] = 6
    assert runtime._operating_cost(outcome, 9) is None


def test_legacy_profit_hidden_from_owner_and_planner(api, discovery):
    client, _ = api
    _, discover, context = discovery
    url = plan(client, [opportunity(employee_id="virtual-writer")])
    report = dict(decision="reallocate_within_approval", contribution_cents=80,
                  business=dict(order_accounting=[dict(gross_profit_cents=85, contribution_cents=80)]))
    ledger.mutate_portfolio(url.split("/")[-1], lambda r, p, s, db: s.update(reviews=[report]))
    discover()
    for view in (client.get(url).json()["reviews"][-1], context["prior_outcome_reviews"][-1]):
        assert view["decision"] == "wait_for_measurement" and view["contribution_cents"] is None
        assert view["business"]["order_accounting"][0]["gross_profit_cents"] is None
