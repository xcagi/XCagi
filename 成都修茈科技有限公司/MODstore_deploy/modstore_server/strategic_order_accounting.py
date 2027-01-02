"""Read-only CNY order review. Costs are order totals, never portfolio budget shares."""

import hashlib
import json
import re
from collections import defaultdict
from datetime import datetime
from itertools import pairwise
from typing import Any

from sqlalchemy import select

from modstore_server.customer_value_classification import amount_cents, parse_datetime
from modstore_server.customer_value_lifecycle import _receipt_evidence
from modstore_server.db.billing import AuthorEarning, Entitlement, PaymentFulfilmentReceipt
from modstore_server.db.customer_value import CustomerValueReceipt as Receipt
from modstore_server.strategic_portfolio import digest


def _cents(value):
    return type(value) is int and value >= 0


def validate_order_cost(data, payment, number, customer):
    """Trusted internal settlement imports only. No customer-facing write endpoint."""
    body = data.get("evidence")
    if not (
        data.get("verification_status") == "verified"
        and data.get("environment") in ("prod", "production")
        and payment
        and number
        and number == (payment.get("out_trade_no") or payment.get("order_no"))
        and customer == f"paid-user:{payment.get('user_id')}"
        and re.fullmatch(r"paid-user:[1-9][0-9]*", customer)
        and data.get("currency", "CNY") == (payment.get("currency") or "CNY") == "CNY"
        and isinstance(body, dict)
        and set(body) == {"component", "basis", "amount_cents", "source_line_sha256"}
        and body.get("component") in ("acquisition", "delivery")
        and body.get("basis")
        in ("settled_order_total_excluding_model", "settled_line_excluding_model")
        and _cents(data.get("amount_cents"))
        and _cents(body.get("amount_cents"))
        and data["amount_cents"] == body["amount_cents"]
        and isinstance(body.get("source_line_sha256"), str)
        and re.fullmatch("[0-9a-f]{64}", body["source_line_sha256"])
        and data.get("source_event_id") == "order-cost:" + body["source_line_sha256"]
    ):
        raise ValueError("verified order cost requires a matching payment and settled CNY line")


def verified_scope(row):
    refs = row.get("cost_refs")
    return (
        row.get("settlement_scope_verified") is True and row.get("missing_costs") == []
        and isinstance(refs, dict) and all(refs.get(k) for k in ("model", "delivery", "acquisition"))
    )


def mask_unverified_reviews(reviews):
    """Only project freshly deserialized history. Preserve the original SQL receipts."""
    for review in reviews:
        business = review.get("business") or {}
        orders = business.get("order_accounting") or []
        incomplete = not orders and bool(business.get("paid_order_count") or business.get("revenue_cents"))
        for row in orders:
            if verified_scope(row):
                continue
            incomplete = True
            if row.get("gross_profit_cents") is not None or row.get("contribution_cents") is not None:
                row.update(gross_profit_cents=None, contribution_cents=None,
                           improvement="complete_cost_evidence", settlement_scope_verified=False)
            row.pop("next_order_adjustment", None)
            if row.get("adjustment_result"):
                row["adjustment_result"]["status"] = "unknown"
        if incomplete:
            for row in orders:
                if not verified_scope(row) and "repurchase_contribution_delta_cents" in row:
                    row["repurchase_contribution_delta_cents"] = None
            review.update(operating_cost_cents=None, contribution_cents=None, attributed_roi_bps=None)
            if review.get("decision") == "reallocate_within_approval":
                review["decision"] = "wait_for_measurement"


def _fulfilment_matches(proof, order, earning, end):
    """Read the exact PaymentFulfilmentReceipt payload format for a paid item."""
    if not proof or proof.completed_at > end.replace(tzinfo=None):
        return False
    identity = [order.get("user_id"), str(earning.gross), earning.item_id,
                str(order.get("plan_id") or "").strip(), "item"]
    if "membership_contract" in order:
        identity.append(json.dumps(order["membership_contract"], sort_keys=True, separators=(",", ":")))
    return proof.payload_sha256 == hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()


def _source_bound(row, body):
    identity = {"receipt_kind": row.receipt_kind, "source_event_id": row.source_event_id}
    return row.receipt_id == "cvr_" + digest(identity)[:48] and row.evidence_digest == digest(body)


def _settlements(payments, end):
    from modstore_server.db.db_base import get_session_factory

    result = defaultdict(list)
    earnings = {}
    with get_session_factory()() as session:
        for earning, owner, proof in session.execute(
            select(AuthorEarning, Entitlement.user_id, PaymentFulfilmentReceipt)
            .outerjoin(
                Entitlement,
                (Entitlement.source_order_id == AuthorEarning.order_id)
                & (Entitlement.catalog_id == AuthorEarning.item_id)
                & Entitlement.is_active.is_(True),
            )
            .outerjoin(
                PaymentFulfilmentReceipt,
                PaymentFulfilmentReceipt.order_no == AuthorEarning.order_id,
            )
            .where(AuthorEarning.order_id.in_(payments))
        ):
            number = earning.order_id
            order = payments[number]
            valid = (
                number not in earnings
                and _fulfilment_matches(proof, order, earning, end)
                and owner
                and str(owner) == str(order.get("user_id"))
                and order.get("order_kind") == "item"
                and str(order.get("item_id")) == str(earning.item_id)
                and earning.status in ("settled", "withdrawn")
                and earning.settled_at
                and earning.created_at <= earning.settled_at <= end.replace(tzinfo=None)
                and earning.gross * 100 == amount_cents(order)
                and 0 <= earning.net <= earning.gross
            )
            earnings[number] = (
                (
                    int(earning.net * 100),
                    digest(
                        [
                            "author_earnings",
                            earning.id,
                            proof.payload_sha256,
                            str(earning.net),
                            earning.settled_at.isoformat(),
                        ]
                    ),
                )
                if valid
                else (None, None)
            )

        for row in session.scalars(
            select(Receipt).where(
                Receipt.receipt_kind == "order_cost",
                Receipt.verification_status == "verified",
                Receipt.order_no.in_(payments),
                Receipt.occurred_at <= end,
                Receipt.currency == "CNY",
                Receipt.environment.in_(("production", "prod")),
            )
        ):
            body = _receipt_evidence(row)
            try:
                validate_order_cost({**vars(row), "evidence": body}, payments[row.order_no],
                                    row.order_no, row.customer_ref)
                valid = _source_bound(row, body) and row.recorded_at <= end.replace(tzinfo=None)
            except ValueError:
                valid = False
            if not valid:
                # An unexplained duplicate or changed ledger line invalidates the total.
                for component in ("acquisition", "delivery"):
                    result[row.order_no, component].append(None)
                continue
            result[row.order_no, body["component"]].append(
                (row.customer_goal_id, row.amount_cents, row.receipt_id,
                 body["source_line_sha256"], body["basis"])
            )
    return result, earnings


def _reconcile(entries, goals, expected):
    # Existing whole-order totals cannot be combined with individual lines.
    if not expected or not entries or any(not row or row[0] not in goals for row in entries):
        return None, None
    lines = {row[3] for row in entries}
    if len(lines) != len(entries) or lines != expected:
        return None, None
    if len(entries) == 1 and entries[0][4] == "settled_order_total_excluding_model":
        return entries[0][1], entries[0][2]
    if any(row[4] != "settled_line_excluding_model" for row in entries):
        return None, None
    return sum(row[1] for row in entries), sorted(row[2] for row in entries)


def _model_cost(tasks, end, tariffs):
    if not tasks:
        return None
    from modstore_server.strategic_portfolio_usage import _cost

    seen = set()
    responses = set()
    total = 0
    for task in tasks:
        if task.get("status") != "completed" or not task.get("calls"):
            return None
        subtotal = 0
        for request, call in task["calls"].items():
            if not request or request in seen:
                return None
            seen.add(request)
            if call.get("response_id"):
                response = (call.get("provider"), call["response_id"])
                if response in responses:
                    return None
                responses.add(response)
            completed = parse_datetime(call.get("completed_at"))
            if (
                call.get("status") != "settled"
                or not completed
                or completed > end
                or call.get("cost_basis") != "approved_tariff_accrual"
                or not _cents(call.get("accrued_cost_cents"))
                or not _cents(call.get("prompt_tokens"))
                or not _cents(call.get("completion_tokens"))
                or not isinstance(call.get("tariff"), dict)
                or call["tariff"] not in tariffs
                or any(call.get(k) != call["tariff"].get(k) for k in ("provider", "model"))
                or any(
                    not _cents(call["tariff"].get(field))
                    for field in ("input_cents_per_million", "output_cents_per_million")
                )
                or _cost(call["prompt_tokens"], call["completion_tokens"], call["tariff"])
                != call["accrued_cost_cents"]
            ):
                return None
            subtotal += call["accrued_cost_cents"]
        if not _cents(task.get("accrued_cost_cents")) or task["accrued_cost_cents"] != subtotal:
            return None
        total += subtotal
    return total


def payment_reconciliation(payments, refund_refs, end):
    """Separate provider collections from confirmed wallet credits. No bank-settlement inference."""
    from modstore_server.customer_value_refunds import REFUND_SOURCE
    from modstore_server.db.db_base import get_session_factory

    refunded = defaultdict(set)
    for ref, rid in refund_refs:
        refunded[ref].add(rid)
    with get_session_factory()() as session:
        credits = {r.receipt_id: r for r in session.scalars(
            select(Receipt).where(Receipt.receipt_id.in_([rid for _, rid in refund_refs]))
        )} if refund_refs else {}
    result = {}
    for number, payment in payments.items():
        ref = digest([f"paid-user:{payment['user_id']}", number])
        total = amount_cents(payment)
        ids = refunded.get(ref, set())
        partial = str(payment.get("refund_status") or "").lower() in {"partial_refunded", "partially_refunded"}
        row = result[ref] = dict(provider_payment_cents=total, wallet_refund_cents=None,
                                 refund_receipts=sorted(ids), refund_status="unresolved" if ids or partial else "none_observed")
        if not ids:
            continue
        events = set()
        amount = 0
        for rid in ids:
            credit = credits.get(rid)
            body = _receipt_evidence(credit)
            tx = body.get("wallet_transaction_id")
            if not (
                credit and credit.receipt_kind == "refund" and credit.verification_status == "verified"
                and credit.order_no == number and credit.customer_ref == f"paid-user:{payment['user_id']}"
                and credit.currency == "CNY" and credit.recorded_at <= end.replace(tzinfo=None)
                and credit.source_event_id == "java-wallet-refund:" + str(body.get("refund_no"))
                and _source_bound(credit, body) and body.get("source") == REFUND_SOURCE
                and body.get("verification") == "java_wallet_credit_confirmed"
                and body.get("order_total_amount_cents") == total
                and body.get("payment_provider") == (payment.get("payment_provider") or payment.get("provider"))
                and body.get("provider_trade_no") == (payment.get("provider_trade_no") or payment.get("trade_no"))
                and body.get("order_no") == number and body.get("user_id") == payment.get("user_id")
                and _cents(tx) and tx and tx not in events
                and 0 < credit.amount_cents == body.get("amount_cents")
            ):
                break
            events.add(tx)
            amount += credit.amount_cents
        else:
            if amount <= total:
                row.update(wallet_refund_cents=amount, refund_status="wallet_credit_verified")
    return result


def order_accounting(
    status: dict[str, Any], payments: dict, proofs: dict, end: datetime
) -> list[dict]:
    """Only compare distinct accepted purchases inside this review. No causal inference."""
    if not payments:
        return []
    settlements, earnings = _settlements(payments, end)
    # Frozen source_refs enumerate expected settlement lines. A subset cannot prove a total.
    expected: dict[tuple, set] = defaultdict(set)
    auth = status.get("authorization") or {}
    approved = (
        auth.get("actor")
        and parse_datetime(auth.get("approved_at"))
        and status.get("proposal_sha256")
        and auth.get("user_id") == status.get("owner_user_id")
        and auth.get("proposal_sha256") == status.get("proposal_sha256")
    )
    tasks: dict[tuple, dict] = defaultdict(dict)
    for item in status["opportunities"]:
        key = item["opportunity_id"]
        task = status.get("tasks", {}).get(key)
        owners = {
            (r["customer_ref"], r["order_no"]) for r in item.get("customer_goal_bindings", [])
        }
        for owner in owners:
            tasks[owner][key] = task if task and len(owners) == 1 else {}
            if approved and len(owners) == 1:
                for ref in item.get("source_refs", []):
                    if ref.startswith("order-cost:"):
                        component, _, line = ref.removeprefix("order-cost:").partition(":")
                        expected[owner, component].add(line)
    by_order: dict[tuple, dict] = defaultdict(dict)
    for proof_key, items in proofs.items():
        by_order[proof_key[1:3]][proof_key] = items
    history: dict[str, list] = defaultdict(list)
    rows = []
    for number, payment in sorted(payments.items()):
        customer = f"paid-user:{payment['user_id']}"
        matched = by_order[customer, number]
        goals = {proof_key[0] for proof_key in matched}
        sources = {}
        costs: dict[str, Any] = {}
        for component in ("acquisition", "delivery"):
            entries = settlements[number, component]
            required = expected[(customer, number), component]
            value, source = _reconcile(entries, goals, required)
            if component == "delivery" and number in earnings:
                # A pending or overlapping payout must never silently become a second total.
                # The approved scope must identify the payout as the entire delivery cost.
                value, source = (
                    earnings[number]
                    if not entries and required == {"author-earning"}
                    else (None, None)
                )
            costs[component] = value
            if source:
                sources[component] = source
        assigned = tasks[customer, number]
        costs["model"] = (
            _model_cost(assigned.values(), end, status.get("limits", {}).get("tariffs", []))
            if approved
            else None
        )
        if costs["model"] is not None:
            sources["model"] = digest(
                [(key, task.get("calls")) for key, task in sorted(assigned.items())]
            )
        missing = [key for key, value in costs.items() if value is None]
        revenue = amount_cents(payment)
        gross = None if missing else revenue - costs["model"] - costs["delivery"]
        net = None if missing else gross - costs["acquisition"]
        entry: dict[str, Any] = {
            "order_ref": digest([customer, number]),
            "payment_ref": digest(
                [
                    payment.get("payment_provider") or payment.get("provider"),
                    payment.get("provider_trade_no") or payment.get("trade_no"),
                ]
            ),
            "outcome_and_acceptance_refs": sorted(
                rid for group in matched.values() for rid, _ in group
            ),
            "cost_refs": sources,
            "currency": "CNY",
            "revenue_cents": revenue,
            **{name + "_cost_cents": value for name, value in costs.items()},
            "model_cost_basis": "approved_tariff_accrual",
            "missing_costs": missing,
            "gross_profit_cents": gross,
            "contribution_cents": net,
            "repurchase_order_ref": None,
            "repurchase_contribution_delta_cents": None,
            "improvement": (
                "complete_cost_evidence"
                if missing
                else (
                    "review_" + max(costs, key=costs.__getitem__) + "_cost"
                    if net is not None and net < 0
                    else "observe_repurchase"
                )
            ),
        }
        entry["settlement_scope_verified"] = not missing and len(sources) == 3
        if entry["settlement_scope_verified"] and net is not None and net < 0:
            component = max(costs, key=costs.__getitem__)
            target = {
                "component": component,
                "baseline_cents": costs[component],
                "max_cost_cents": max(0, costs[component] + net),
                "requires_approval": True,
            }
            target["source_ref"] = (
                f"order-adjustment:{component}:max-cents={target['max_cost_cents']}:"
                + status["decision_id"]
                + ":"
                + digest(
                    [
                        entry["order_ref"],
                        entry["payment_ref"],
                        entry["outcome_and_acceptance_refs"],
                        sources,
                        revenue,
                        target,
                    ]
                )
            )
            entry["next_order_adjustment"] = target
        rows.append(entry)
        accepted_at = max(at for group in matched.values() for _, at in group)
        history[customer].append((parse_datetime(payment["paid_at"]), accepted_at, entry))
    for purchases in history.values():
        purchases.sort(key=lambda x: x[0])
        for (_, accepted, previous), (paid, _, next_order) in pairwise(purchases):
            if paid <= accepted:
                continue
            previous["repurchase_order_ref"] = next_order["order_ref"]
            if not previous["missing_costs"] and not next_order["missing_costs"]:
                previous["repurchase_contribution_delta_cents"] = (
                    next_order["contribution_cents"] - previous["contribution_cents"]
                )
                if previous["improvement"] == "observe_repurchase":
                    previous["improvement"] = "compare_repeat_order_costs"
    return rows


def evaluate_adjustments(status, outcome):
    """Measure only references frozen in a later, separately approved proposal."""
    from modstore_server.strategic_portfolio import PortfolioError, portfolio_status
    from modstore_server.strategic_portfolio_runtime import _business_outcome

    auth = status.get("authorization") or {}
    approved_at = parse_datetime(auth.get("approved_at"))
    if not (
        approved_at
        and auth.get("actor")
        and auth.get("user_id") == status["owner_user_id"]
        and auth.get("proposal_sha256") == status["proposal_sha256"]
    ):
        return
    rows = {row["order_ref"]: row for row in outcome.get("order_accounting") or []}
    if not rows:
        return
    references: dict[str, set] = defaultdict(set)
    for item in status["opportunities"]:
        refs = {r for r in item["source_refs"] if r.startswith("order-adjustment:")}
        orders = {
            (r["customer_ref"], r["order_no"]) for r in item.get("customer_goal_bindings", [])
        }
        if len(orders) == 1 and refs:
            customer, number = orders.pop()
            references[digest([customer, number])].update((customer, ref) for ref in refs)
    for order_ref, candidates in references.items():
        row = rows.get(order_ref)
        if not row:
            continue
        if len(candidates) != 1:
            row["adjustment_result"] = {"status": "unknown"}
            continue
        customer, ref = candidates.pop()
        row["adjustment_result"] = {"source_ref": ref, "status": "unknown"}
        prior_id = ref.split(":", 3)[-1].rpartition(":")[0]
        if (
            not prior_id
            or prior_id == status["decision_id"]
            or row["missing_costs"]
            or not row.get("settlement_scope_verified")
        ):
            continue
        try:
            prior = portfolio_status(prior_id, owner_user_id=status["owner_user_id"])
        except PortfolioError:
            continue
        originals = {
            digest([customer, r["order_no"]])
            for op in prior["opportunities"]
            for r in op.get("customer_goal_bindings", [])
            if r["customer_ref"] == customer and r["order_no"] != number
        }

        def matches(old, originals=originals, ref=ref):
            return (
                old["order_ref"] in originals
                and old.get("next_order_adjustment", {}).get("source_ref") == ref
            )

        if not any(
            matches(old)
            for review in prior.get("reviews", [])
            if (moment := parse_datetime(review.get("at"))) and moment < approved_at
            for old in review["business"].get("order_accounting") or []
        ):
            continue
        # Re-resolve the original payment, refund and cost evidence at review time.
        for old in _business_outcome(prior).get("order_accounting") or []:
            if matches(old) and old["payment_ref"] != row["payment_ref"]:
                target = old["next_order_adjustment"]
                observed = row[target["component"] + "_cost_cents"]
                row["adjustment_result"] = {
                    **target,
                    "source_order_ref": old["order_ref"],
                    "approved_proposal_sha256": status["proposal_sha256"],
                    "actual_cents": observed,
                    "delta_cents": observed - target["baseline_cents"],
                    "status": "met" if observed <= target["max_cost_cents"] else "missed",
                }
