"""Offline ledger integration through the original proposal, fulfilment and review handlers."""

from datetime import UTC, datetime

import pytest
from fastapi import HTTPException

from modstore_server import author_earnings as payouts
from modstore_server import customer_value_payment_source as payments
from modstore_server import strategic_portfolio as portfolio
from modstore_server import strategic_portfolio_api as api
from modstore_server import strategic_portfolio_runtime as runtime
from modstore_server import strategic_portfolio_usage as usage
from modstore_server.customer_value_evidence import append_customer_value_receipt
from modstore_server.db.billing import AuthorEarning
from modstore_server.db.catalog import CatalogItem
from modstore_server.db.identity import User
from modstore_server.payment_fulfilment import fulfill_order_atomic
from modstore_server.strategic_customer_outcomes import load_customer_goal_bindings
from tests import test_strategic_portfolio as fixtures

database = fixtures.database


def test_approved_settlement_and_followup(database, monkeypatch):
    fixtures.seed_owner(database)
    with database() as db:
        db.add_all([User(id=i, username=f"fictional-{i}", password_hash="unused") for i in (8, 9)])
        db.add(
            CatalogItem(id=20, pkg_id="fictional-addon", name="Offline", version="1", author_id=9)
        )
        db.commit()
        admin = db.get(User, 7)
    orders = {}
    monkeypatch.setattr(payouts, "get_session_factory", lambda: database)
    monkeypatch.setattr(
        payments,
        "load_authoritative_payment_orders",
        lambda _: dict(
            source_available=True, source_authoritative=True, orders=list(orders.values())
        ),
    )
    kpi = dict(baseline=0, target=1, comparison="ge", unit="exports", measurement_window="day")

    def record(key, kind, body, **extra):
        return append_customer_value_receipt(
            dict(
                receipt_kind=kind,
                verification_status="verified",
                environment="production",
                customer_ref="paid-user:8",
                customer_goal_id=key,
                order_no=key,
                source_event_id=extra.pop("event", key + kind),
                evidence=body,
                **extra,
            ),
            payment_order=orders[key],
            session_factory=database,
        )

    def run(key, amounts, adjustment=None, *, include_payout=True):
        order = orders[key] = dict(
            out_trade_no=key,
            user_id=8,
            status="paid",
            order_kind="item",
            item_id=20,
            total_amount="10.00",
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
        lines = [portfolio.digest([key, i]) for i in range(len(amounts))]
        refs = ["order-cost:acquisition:" + line for line in lines]
        if include_payout:
            refs.append("order-cost:delivery:author-earning")
        if adjustment:
            refs.append(adjustment)
        op = fixtures.opportunity(
            key,
            source_refs=refs,
            customer_goal_ids=[key],
            customer_goal_bindings=load_customer_goal_bindings(8, key, [key]),
        )
        proposal = api.propose_portfolio(
            api.ProposalRequest(
                goal="Offline order review",
                period="Q1",
                limits=fixtures.limits(),
                opportunities=[op],
                idempotency_key=key,
            ),
            admin,
        )
        decision = proposal["decision"]["decision_id"]
        with pytest.raises(HTTPException):
            api.plan_portfolio(decision, admin)
        api.approve_portfolio(
            decision,
            api.ApprovalRequest(
                expected_proposal_sha256=proposal["decision"]["decision_payload"]["proposal_sha256"]
            ),
            admin,
        )
        api.plan_portfolio(decision, admin)
        task = runtime._claim(decision, 7)
        order["paid_at"] = datetime.now(UTC).isoformat()
        fulfill_order_atomic(key, order, database)
        with usage.portfolio_usage_scope(decision, key, task["lease_token"]):
            held = usage.prepare_platform_call("test", "model", [], 10)
            usage.complete_platform_call(
                held, {"usage": {"prompt_tokens": 10, "completion_tokens": 2}}
            )
        sha = portfolio.digest(key)
        runtime._finish(
            task, dict(ok=True, status="completed", artifact_id=key, artifact_sha256=sha), 1
        )
        record(
            key,
            "outcome",
            dict(
                kpi,
                artifact_sha256=sha,
                measured_value=1,
                source_material_summary="offline export",
                source_material_sha256=sha,
            ),
            artifact_id=key,
        )
        record(
            key,
            "acceptance",
            dict(artifact_sha256=sha, customer_confirmed=True),
            artifact_id=key,
            acceptance_id=key,
        )

        def review():
            result = api.review_portfolio(decision, admin)["business"]
            assert api.get_portfolio(decision, admin)["reviews"][-1]["business"] == result
            return result["order_accounting"][0]

        for line, cents in zip(lines, amounts, strict=True):
            assert review()["acquisition_cost_cents"] is None
            for expected in (True, False):
                assert (
                    record(
                        key,
                        "order_cost",
                        dict(
                            component="acquisition",
                            basis="settled_line_excluding_model",
                            amount_cents=cents,
                            source_line_sha256=line,
                        ),
                        amount_cents=cents,
                        event="order-cost:" + line,
                    )["created"]
                    is expected
                )
        pending = review()
        assert pending["delivery_cost_cents"] is None and pending["gross_profit_cents"] is None
        with database() as db:
            earning = db.query(AuthorEarning).filter_by(order_id=key).one()
        payouts.admin_settle_earnings(payouts.SettleDTO(earning_ids=[earning.id]), admin)
        return review

    first = run("original", [500, 400])
    row = first()
    assert row["acquisition_cost_cents"] == 900 and row["delivery_cost_cents"] == 700
    assert row["model_cost_cents"] == 1 and row["contribution_cents"] == -601
    assert row["settlement_scope_verified"]
    assert len(row["cost_refs"]["acquisition"]) == 2
    orders["original"]["plan_id"] = "different-fulfilment"
    mismatch = first()
    assert mismatch["delivery_cost_cents"] is mismatch["contribution_cents"] is None
    del orders["original"]["plan_id"]
    target = row["next_order_adjustment"]
    assert target["requires_approval"] and target["max_cost_cents"] == 299
    second = run("repeat", [200], target["source_ref"])
    result = second()["adjustment_result"]
    assert result["status"] == "met" and result["delta_cents"] == -700
    assert result["source_order_ref"] == row["order_ref"]
    missed = run("overbudget", [320], target["source_ref"])
    assert missed()["adjustment_result"]["status"] == "missed"
    changed = run("changed", [100], target["source_ref"].replace("max-cents=299", "max-cents=999"))
    assert changed()["adjustment_result"]["status"] == "unknown"
    unbound = run("unbound", [100], target["source_ref"], include_payout=False)
    assert unbound()["delivery_cost_cents"] is None
    assert unbound()["adjustment_result"]["status"] == "unknown"
    orders["original"]["refund_status"] = "partial_refunded"
    assert second()["adjustment_result"]["status"] == "unknown"
    del orders["original"]["refund_status"]
    record("original", "refund", {}, amount_cents=1000)
    assert second()["adjustment_result"]["status"] == "unknown"
