"""Offline review through the portfolio, usage and append-only receipt stores."""

from datetime import UTC, datetime

import pytest

from modstore_server import customer_value_payment_source as payments
from modstore_server import strategic_portfolio as portfolio
from modstore_server import strategic_portfolio_runtime as runtime
from modstore_server import strategic_portfolio_usage as usage
from modstore_server.customer_value_evidence import append_customer_value_receipt
from modstore_server.customer_value_refunds import reconcile_wallet_refunds
from modstore_server.db.customer_value import CustomerValueReceipt
from modstore_server.strategic_customer_outcomes import load_customer_goal_bindings
from tests import test_strategic_portfolio as fixtures
from tests.test_customer_value_refunds import install_refund_gateway, native_refund_row

database = fixtures.database


def test_order_review_reads_back_costs_repeat_and_refund(database, monkeypatch):
    orders = {}
    monkeypatch.setattr(
        payments,
        "load_authoritative_payment_orders",
        lambda _: {
            "source_available": True,
            "source_authoritative": True,
            "orders": list(orders.values()),
        },
    )
    kpi = dict(baseline=0, target=1, comparison="ge", unit="exports", measurement_window="day")

    def record(key, kind, evidence, **fields):
        order = orders[key]
        return append_customer_value_receipt(
            dict(
                receipt_kind=kind,
                verification_status="verified",
                environment="production",
                customer_ref=f"paid-user:{order['user_id']}",
                customer_goal_id="goal-" + key,
                order_no=key,
                source_event_id=fields.pop("source_event_id", key + "-" + kind),
                evidence=evidence,
                **fields,
            ),
            payment_order=order,
            session_factory=database,
        )

    def cost(key, component, amount, *, line=None):
        line = line or portfolio.digest([key, component])
        return record(
            key,
            "order_cost",
            {
                "component": component,
                "basis": "settled_order_total_excluding_model",
                "source_line_sha256": line,
                "amount_cents": amount,
            },
            amount_cents=amount,
            source_event_id="order-cost:" + line,
        )

    rows = []
    for key, user in (("a", 8), ("b", 8), ("c", 9)):
        orders[key] = dict(
            out_trade_no=key,
            user_id=user,
            status="paid",
            order_kind="item",
            amount_cents=1000,
            payment_provider="alipay",
            provider_trade_no="trade-" + key,
            provider_verification="alipay_signed_callback",
            environment="production",
            paid_at=datetime.now(UTC).isoformat(),
        )
        record(
            key,
            "goal",
            dict(kpi, customer_confirmed=True, agreement_sha256="a" * 64),
            lifecycle_v2=True,
        )
        goals = ["goal-" + key]
        rows.append(
            fixtures.opportunity(
                key,
                customer_goal_ids=goals,
                customer_goal_bindings=load_customer_goal_bindings(user, key, goals),
                source_refs=[
                    f"order-cost:{part}:" + portfolio.digest([key, part])
                    for part in ("delivery", "acquisition")
                ] if user == 8 else ["incident:1"],
                cost_cents=25,
                tokens=20000,
            )
        )
    decision = fixtures.proposal(database, rows=rows)
    portfolio.plan_portfolio(decision)
    sequence = []
    for _ in rows:
        task = runtime._claim(decision, 7)
        key = task["opportunity_id"]
        sequence.append(key)
        orders[key]["paid_at"] = datetime.now(UTC).isoformat()
        with usage.portfolio_usage_scope(decision, key, task["lease_token"]):
            held = usage.prepare_platform_call("test", "model", [], 10)
            usage.complete_platform_call(
                held, {"usage": {"prompt_tokens": 10, "completion_tokens": 2}}
            )
        artifact = portfolio.digest(key)
        runtime._finish(
            task, dict(ok=True, status="completed", artifact_id=key, artifact_sha256=artifact), 1
        )
        record(
            key,
            "outcome",
            dict(
                kpi,
                artifact_sha256=artifact,
                measured_value=1,
                source_material_summary="fictional export",
                source_material_sha256=artifact,
            ),
            artifact_id=key,
        )
        record(
            key,
            "acceptance",
            dict(artifact_sha256=artifact, customer_confirmed=True),
            artifact_id=key,
            acceptance_id=key,
        )
    first, second = [key for key in sequence if key != "c"]

    def review():
        result = runtime.review_portfolio(decision)["business"]
        assert portfolio.portfolio_status(decision)["reviews"][-1]["business"] == result
        return {row["order_ref"]: row for row in result["order_accounting"]}

    def ref(key):
        return portfolio.digest(["paid-user:" + str(orders[key]["user_id"]), key])

    initial = review()
    original = initial[ref(first)]
    assert original["model_cost_cents"] == 1 and original["gross_profit_cents"] is None
    assert original["missing_costs"] == ["acquisition", "delivery"]
    assert original["repurchase_order_ref"] == ref(second)
    assert initial[ref("c")]["repurchase_order_ref"] is None
    assert cost(first, "acquisition", 0)["created"]
    assert not cost(first, "acquisition", 0)["created"]
    with pytest.raises(ValueError, match="already attributed"):
        cost(second, "acquisition", 0, line=portfolio.digest([first, "acquisition"]))
    cost(first, "delivery", 1200)
    cost(second, "acquisition", 100)
    for invalid in (None, False, -1, "5", 1.2):
        with pytest.raises(ValueError):
            cost(second, "delivery", invalid)
    current = review()
    assert current[ref(first)]["gross_profit_cents"] == -201
    assert current[ref(second)]["gross_profit_cents"] is None
    assert current[ref("c")] == initial[ref("c")]
    cost(second, "delivery", 50)
    current = review()
    assert current[ref(second)]["settlement_scope_verified"]
    assert current[ref(second)]["gross_profit_cents"] == 949
    assert current[ref(second)]["contribution_cents"] == 849
    assert current[ref(first)]["repurchase_contribution_delta_cents"] == 1050
    assert current[ref(first)]["improvement"] == "review_delivery_cost"
    assert len(current[ref(first)]["outcome_and_acceptance_refs"]) == 2
    assert set(current[ref(first)]["cost_refs"]) == {"acquisition", "delivery", "model"}
    state = portfolio.portfolio_status(decision)
    state["tasks"][first]["calls"] = {}
    without_usage = runtime._business_outcome(state)["order_accounting"]
    unknown = next(row for row in without_usage if row["order_ref"] == ref(first))
    assert unknown["missing_costs"] == ["model"] and unknown["gross_profit_cents"] is None
    assert current[ref(second)] in without_usage
    other_trade = orders[second]["provider_trade_no"]
    orders[second]["provider_trade_no"] = orders[first]["provider_trade_no"]
    ambiguous = runtime.review_portfolio(decision)["business"]
    assert ambiguous["status"] == "unknown" and ambiguous["revenue_cents"] is None
    orders[second]["provider_trade_no"] = other_trade
    absent = orders.pop(second)
    pending = runtime.review_portfolio(decision)
    orders[second] = absent
    assert pending["business"]["unreconciled_order_refs"] == [ref(second)]
    assert pending["contribution_cents"] is None
    orders[second]["refund_status"] = "partial_refunded"
    assert ref(second) not in review()
    partial = portfolio.portfolio_status(decision)["reviews"][-1]
    assert partial["contribution_cents"] is None
    assert partial["business"]["payment_reconciliation"][ref(second)]["refund_status"] == "unresolved"
    del orders[second]["refund_status"]
    at = datetime.now(UTC)
    credit = native_refund_row(user_id=8, order_no=second, now=at)
    credit.update(
        amount_cents=1000,
        order_total_amount_cents=1000,
        paid_at=orders[second]["paid_at"],
        provider_trade_no=other_trade,
        credited_at=at.isoformat(),
        refunded_at=at.isoformat(),
    )
    install_refund_gateway(monkeypatch, [credit], at=at)
    assert reconcile_wallet_refunds(window_days=1, session_factory=database, now=at)["created"] == 1
    assert (
        reconcile_wallet_refunds(window_days=1, session_factory=database, now=at)["existing"] == 1
    )
    with database() as session:
        refund = session.query(CustomerValueReceipt).filter_by(receipt_kind="refund").one()

    after = review()
    assert portfolio.portfolio_status(decision)["reviews"][-1]["business"]["excluded_refunds"] == [
        {"order_ref": ref(second), "receipt_id": refund.receipt_id}
    ]
    reconciled = portfolio.portfolio_status(decision)["reviews"][-1]
    payment = reconciled["business"]["payment_reconciliation"][ref(second)]
    assert payment["provider_payment_cents"] == payment["wallet_refund_cents"] == 1000
    assert payment["refund_status"] == "wallet_credit_verified"
    assert payment["refund_receipts"] == [refund.receipt_id]
    assert reconciled["operating_cost_cents"] is None
    assert ref(second) not in after
    assert after[ref(first)]["repurchase_order_ref"] is None
    assert after[ref(first)]["gross_profit_cents"] == -201
    assert after[ref("c")] == initial[ref("c")]
    # An old decision has genuine total receipts but no approved settlement scope.
    cost("c", "delivery", 90)
    cost("c", "acquisition", 0)
    legacy = review()[ref("c")]
    assert legacy["revenue_cents"] == 1000 and not legacy["settlement_scope_verified"]
    assert legacy["delivery_cost_cents"] is legacy["acquisition_cost_cents"] is None
    assert legacy["gross_profit_cents"] is legacy["contribution_cents"] is None
    assert "next_order_adjustment" not in legacy
    cost(first, "delivery", 900, line=portfolio.digest("conflicting settlement"))
    assert review()[ref(first)]["gross_profit_cents"] is None
