"""Real private delivery HTTP+SQL through original checkout with synthetic provider I/O."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest

from modstore_server.account_license_plans import STANDARD_PLAN_ID
from modstore_server.models import AiModelPrice, get_session_factory
from modstore_server.models_cs import CustomerServiceAuditLog, CustomerServiceTicket
from tests.test_custom_delivery_purchase_terms import ENDPOINT, REQUEST
from tests.test_customer_service_api import (
    _as_user,
    _grant_permanent_purchase,
    _make_user,
)

pytest_plugins = (
    "tests.test_custom_delivery_purchase_terms",
    "tests.test_xiaoc_life_chat",
)

POLICY = {
    "version": "fixture-only-2026",
    "labor_per_day_cny": "100.00",
    "provider": "synthetic-fixture-provider",
    "model": "synthetic-fixture-model",
    "target_margin_bps": 2000,
    "minimum_margin_bps": 1000,
    "maximum_discount_bps": 1500,
    "max_days": 10,
    "max_input_k": 100,
    "max_output_k": 100,
    "max_quote_cny": "2000.00",
    "valid_hours": 24,
}
BODY = {"expected_revision": 0, "days": 3, "input_k": 10, "output_k": 10}


def _configure(monkeypatch, admin):
    monkeypatch.setenv(
        "MODSTORE_CUSTOM_DELIVERY_QUOTE_POLICY",
        json.dumps({**POLICY, "authorized_market_admin_ids": [admin.id]}),
    )
    with get_session_factory()() as db:
        db.query(AiModelPrice).filter_by(
            provider=POLICY["provider"], model=POLICY["model"]
        ).delete()
        db.add(
            AiModelPrice(
                provider=POLICY["provider"],
                model=POLICY["model"],
                enabled=True,
                official_input_price_per_1k=Decimal("1.00"),
                official_output_price_per_1k=Decimal("2.00"),
                official_source="synthetic-price-fixture",
                official_synced_at=datetime.now(UTC),
            )
        )
        db.commit()


def _create(client, owner):
    _grant_permanent_purchase(owner.id, STANDARD_PLAN_ID)
    with _as_user(owner):
        created = client.post(ENDPOINT, json=REQUEST)
    assert created.status_code == 200, created.text
    return created.json()


def _terms(result):
    assert result.status_code == 200, result.text
    return result.json()["custom_delivery"]["crm"]["quote"]


def _decision(quote, action, **extra):
    return {
        "revision": quote["revision"],
        "terms_sha256": quote["terms_sha256"],
        "action": action,
        **extra,
    }


def test_undefined_policy_never_makes_offer(client, customization, monkeypatch):
    owner, start = customization
    monkeypatch.delenv("MODSTORE_CUSTOM_DELIVERY_QUOTE_POLICY", raising=False)
    ticket = _create(client, owner)
    with _as_user(_make_user("policy_admin", admin=True)):
        response = client.post(f"{ENDPOINT}/{ticket['id']}/quote-proposal", json=BODY)
    assert response.status_code == 409
    assert "报价权限未配置" in response.text
    start.assert_not_awaited()


def test_real_quote_counter_confirm_checkout_receipt(client, customization, monkeypatch, tmp_path):
    from modstore_server import payment_cs_internal

    owner, start = customization
    other = _make_user("other_customer")
    admin = _make_user("seller", admin=True)
    _configure(monkeypatch, admin)
    # The original customer-service chat creates the customer message, not direct SQL.
    from modstore_server import customer_service_orchestrator
    from modstore_server.models_cs import CustomerServiceMessage

    monkeypatch.setenv("MODSTORE_CS_LLM_INTENT", "0")
    monkeypatch.setattr(
        customer_service_orchestrator,
        "_xiaoc_general_reply",
        lambda *_args, **_kwargs: "已了解定制需求，请确认工单范围。",
    )
    _grant_permanent_purchase(owner.id, STANDARD_PLAN_ID)
    _grant_permanent_purchase(other.id, STANDARD_PLAN_ID)
    with _as_user(owner):
        chat = client.post("/api/customer-service/chat", json={"message": REQUEST["requirements"]})
        assert chat.status_code == 200, chat.text
    session_id = chat.json()["session"]["id"]
    with get_session_factory()() as db:
        source = (
            db.query(CustomerServiceMessage)
            .filter_by(session_id=session_id, user_id=owner.id, role="user")
            .one()
        )
        source_id = source.id
        assistant_id = (
            db.query(CustomerServiceMessage)
            .filter_by(session_id=session_id, user_id=owner.id, role="assistant")
            .one()
            .id
        )
    body = {**REQUEST, "source_message_id": source_id}
    with _as_user(other):
        assert client.post(ENDPOINT, json=body).status_code == 404
    with _as_user(owner):
        assert (
            client.post(ENDPOINT, json={**body, "source_message_id": assistant_id}).status_code
            == 404
        )
        result = client.post(ENDPOINT, json=body)
        assert result.status_code == 200, result.text
        ticket = result.json()
        replay = client.post(ENDPOINT, json=body)
        assert replay.status_code == 200 and replay.json()["id"] == ticket["id"]
        assert client.post(ENDPOINT, json={**body, "title": "另一个范围"}).status_code == 409
    tid, number = ticket["id"], ticket["ticket_no"]
    route = f"{ENDPOINT}/{tid}"
    with _as_user(owner):
        assert client.post(route + "/quote-proposal", json=BODY).status_code == 403
        assert client.post(route + "/payment-checkout", json={}).status_code == 409
    # The original seller route must not substitute an unversioned offer, even
    # before the governed proposal is created.
    with _as_user(admin):
        response = client.post(
            route + "/crm",
            json={
                "section": "quote",
                "status": "accepted",
                "number": "OLD-CRM",
                "amount": 1,
            },
        )
        assert response.status_code == 409, response.text
        v1 = _terms(client.post(route + "/quote-proposal", json=BODY))
        assert v1["amount"] == 412.5 and v1["revision"] == 1
        assert v1["status"] == "sent"
        assert "labor_per_day_cny" not in v1 and "minimum_margin_bps" not in v1
        assert (
            client.post(
                route + "/crm",
                json={
                    "section": "quote",
                    "status": "accepted",
                    "number": "FORGED",
                    "amount": 1,
                },
            ).status_code
            == 409
        )
        assert (
            client.post(route + "/quote-decision", json=_decision(v1, "accept")).status_code == 404
        )
    with _as_user(other):
        assert (
            client.post(route + "/quote-decision", json=_decision(v1, "accept")).status_code == 404
        )
    with _as_user(owner):
        assert client.post(route + "/payment-checkout", json={}).status_code == 409
        counter = _terms(
            client.post(
                route + "/quote-decision",
                json=_decision(v1, "counter", counter_amount="380.00"),
            )
        )
        assert counter["customer_decision"] == "counter" and counter["counter_amount"] == 380
    with _as_user(admin):
        assert (
            client.post(
                route + "/quote-proposal",
                json={**BODY, "expected_revision": 1, "requested_amount": "350"},
            ).status_code
            == 409
        )
        assert (
            client.post(
                route + "/quote-proposal",
                json={**BODY, "expected_revision": 0, "requested_amount": "380"},
            ).status_code
            == 409
        )
        v2 = _terms(
            client.post(
                route + "/quote-proposal",
                json={**BODY, "expected_revision": 1, "requested_amount": "380"},
            )
        )
        assert v2["revision"] == 2 and v2["amount"] == 380
        assert v2["terms_sha256"] != v1["terms_sha256"]
    with _as_user(owner):
        assert (
            client.post(route + "/quote-decision", json=_decision(v1, "accept")).status_code == 409
        )
        assert (
            _terms(client.post(route + "/quote-decision", json=_decision(v2, "accept")))["status"]
            == "accepted"
        )
    with _as_user(admin):
        assert (
            client.post(
                route + "/quote-proposal", json={**BODY, "expected_revision": 2}
            ).status_code
            == 409
        )
        assert (
            client.post(
                route + "/crm",
                json={
                    "section": "payment",
                    "status": "paid",
                    "amount": 380,
                    "reference": "FAKE",
                },
            ).status_code
            == 409
        )
    start.assert_not_awaited()

    order = {
        "out_trade_no": "SYNTH-CUSTOM-ORDER",
        "user_id": owner.id,
        "status": "pending",
        "total_amount": "380.00",
        "order_kind": "custom_delivery",
        "trade_no": "SYNTH-TRADE",
    }
    calls = []

    def transport(request):
        if request.method == "POST":
            payload = json.loads(request.content)
            calls.append(payload)
            assert payload["user_id"] == owner.id
            assert payload["ticket_no"] == number
            assert payload["total_amount"] == "380.00"
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "order_id": order["out_trade_no"],
                    "type": "precreate",
                    "checkout_path": "/checkout/SYNTH-CUSTOM-ORDER",
                },
            )
        assert request.url.params["user_id"] == str(owner.id)
        return httpx.Response(200, json={"ok": True, "orders": [order], "total": 1})

    mock = httpx.MockTransport(transport)
    sync_client, async_client = httpx.Client, httpx.AsyncClient
    monkeypatch.setenv("PAYMENT_BACKEND", "java")
    monkeypatch.setenv("MODSTORE_INTERNAL_API_KEY", "isolated-synthetic-governed-quote")
    monkeypatch.setattr(
        payment_cs_internal.httpx,
        "Client",
        lambda **kw: sync_client(transport=mock, **kw),
    )
    monkeypatch.setattr(
        payment_cs_internal.httpx,
        "AsyncClient",
        lambda **kw: async_client(transport=mock, **kw),
    )
    with _as_user(owner):
        first = client.post(route + "/payment-checkout", json={})
        replay = client.post(route + "/payment-checkout", json={})
        assert first.status_code == replay.status_code == 200, (first.text, replay.text)
        assert first.json()["order_id"] == replay.json()["order_id"]
        assert len(calls) == 1
        assert (
            client.post(route + "/payment-checkout", json={"pay_channel": "wechat"}).status_code
            == 409
        )

        def delivery():
            response = client.get(ENDPOINT)
            assert response.status_code == 200, response.text
            return next(
                row["custom_delivery"] for row in response.json()["items"] if row["id"] == tid
            )

        order.update(
            status="paid", total_amount="412.50", refund_status="none", refunded_amount="0"
        )  # Wrong stale quote amount.
        assert delivery()["stage"] == "commerce"
        start.assert_not_awaited()
        order.update(total_amount="380.00", user_id=other.id)
        assert delivery()["stage"] == "commerce"
        start.assert_not_awaited()
        order["user_id"] = owner.id
        for status, amount in (("pending", "0"), ("partial_refunded", "1"), ("rejected", "1")):
            order.update(refund_status=status, refunded_amount=amount)
            assert delivery()["stage"] == "commerce"
            start.assert_not_awaited()
        order.update(refund_status="none", refunded_amount="0.00")
        paid = delivery()
        assert paid["commerce_ready"] and paid["stage"] == "production"
        assert paid["crm"]["payment"]["amount_paid"] == 380
        assert delivery()["runs"] == paid["runs"]
    start.assert_awaited_once()

    # Keep the very same paid ticket and production generation. Only producer I/O
    # is a fixture; actual Ed25519 signing, original entitlement, download grants
    # and client receipt verification continue through the original API.
    from modstore_server import customer_delivery_receipts, workbench_api
    from modstore_server.customer_delivery_receipts import canonical_sha256
    from tests.customer_delivery_fixture import signed_artifact

    generation = paid["runs"][-1]["session_id"]
    record = signed_artifact(tmp_path, monkeypatch, owner.id, tid, generation=generation)
    snapshot = {
        "id": generation,
        "user_id": owner.id,
        "ticket_id": tid,
        "status": "done",
        "intent": "mod",
        "steps": [{"id": "complete", "status": "done"}],
        "artifact": {"mod_id": record["id"], "validation_summary": {"ok": True}},
        "verified_artifacts": [record],
    }

    async def producer_snapshot(session_id, user_id):
        assert session_id == generation and user_id == owner.id
        return dict(snapshot)

    monkeypatch.setattr(workbench_api, "get_workbench_session_snapshot", producer_snapshot)
    with _as_user(other):
        assert client.get(route + "/artifacts/module/download").status_code == 404
    with _as_user(owner):
        assert delivery()["stage"] == "acceptance"
        assert client.get(route + "/artifacts/module/download").status_code == 409
    with _as_user(admin):
        internal = client.post(
            route + "/decision", json={"action": "accept", "note": "模拟内部审核"}
        )
        assert internal.status_code == 200, internal.text
        assert internal.json()["custom_delivery"]["acceptance_status"] == "internal_approved"
    with _as_user(owner):
        accepted = client.post(
            route + "/decision", json={"action": "accept", "note": "模拟客户验收"}
        )
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["custom_delivery"]["stage"] == "delivering"
        order["refund_status"] = "pending"
        assert client.get(route + "/artifacts/module/download").status_code == 409
        order["refund_status"] = "none"
        downloaded = client.get(route + "/artifacts/module/download")
        assert downloaded.status_code == 200, downloaded.text
        assert downloaded.headers["x-delivery-artifact-sha256"] == record["package_sha256"]
        receipt = {
            "artifact_kind": "module",
            "artifact_id": record["id"],
            "installed_version": record["version"],
            "receipt_token": downloaded.headers["x-delivery-receipt-token"],
            "receipt_id": "synthetic-quote-install",
            "stage": "installed",
            "client_instance_id": "synthetic-quote-client",
            "package_sha256": record["package_sha256"],
        }
        order["refund_status"] = "refunded"
        assert client.post(route + "/installed", json=receipt).status_code == 409
        order["refund_status"] = "none"
        installed = client.post(route + "/installed", json=receipt)
        assert installed.status_code == 200, installed.text
        assert installed.json()["status"] == "processing"
        monkeypatch.setattr(
            customer_delivery_receipts,
            "trusted_host_release",
            lambda sha: {"git_sha": sha, "source_ref": "main"},
        )
        probe = {
            "case_id": "fixture-case",
            "passed": True,
            "observations": {"rows": 2},
            "observed_at": "2026-09-06T00:00:00Z",
        }
        runtime = {
            **receipt,
            "receipt_id": "synthetic-quote-runtime",
            "stage": "running",
            "host_sha": "c" * 40,
            "runtime_files_sha256": record["runtime_files_sha256"],
            "business_verification": {
                **probe,
                "evidence_sha256": canonical_sha256(probe),
            },
        }
        completed = client.post(route + "/installed", json=runtime)
        assert completed.status_code == 200, completed.text
        assert completed.json()["custom_delivery"]["stage"] == "delivered"
        assert completed.json()["status"] == "resolved"
        assert client.post(route + "/installed", json=runtime).json()["receipt"]["replayed"] is True
    with get_session_factory()() as db:
        row = db.get(CustomerServiceTicket, tid)
        evidence = json.loads(row.evidence_json)
        assert evidence["source_customer_message"]["session_id"] == session_id
        assert evidence["source_customer_message"]["message_id"] == source_id
        assert evidence["quote_checkout_claim"]["terms_sha256"] == v2["terms_sha256"]
        assert len(evidence["payment_attempts"]) == 1
        assert evidence["quote_history"][0]["revision"] == 1
        assert (
            db.query(CustomerServiceAuditLog)
            .filter_by(ticket_id=tid, event_type="custom_delivery_payment_verified")
            .count()
            == 1
        )

    # Operations must re-read the same evidence even after a successful handoff.
    from modstore_server import customer_value_payment_source, production_line_business

    settled = dict(
        order,
        paid_at=datetime.now(UTC).isoformat(),
        payment_environment="production",
        payment_provider="alipay",
        provider_verification="java_gateway_verified",
    )
    monkeypatch.setattr(
        customer_value_payment_source,
        "load_authoritative_payment_orders",
        lambda _: dict(
            source_available=True,
            source_authoritative=True,
            source_owner="offline-fixture",
            orders=[settled],
        ),
    )

    def review():
        return production_line_business.observe_business_step(
            "O8", {"business": {"ticket_id": tid}}
        )["result"]

    initial = review()
    assert initial["status"] == "completed", initial
    for field, value in (
        ("total_amount", "412.50"),
        ("refund_status", "pending"),
        ("refunded_amount", "0.01"),
        ("trade_no", "another-trade"),
    ):
        before = settled[field]
        settled[field] = value
        assert review()["status"] == "waiting_evidence", field
        settled[field] = before
    assert review() == initial
    assert initial["evidence"]["admin_action_count"] == 3


def test_lost_checkout_response_blocks_duplicate(client, customization, monkeypatch):
    from modstore_server import customer_service_delivery_payment_api as payment

    owner, start = customization
    admin = _make_user("seller2", admin=True)
    _configure(monkeypatch, admin)
    ticket = _create(client, owner)
    route = f"{ENDPOINT}/{ticket['id']}"
    with _as_user(admin):
        quote = _terms(client.post(route + "/quote-proposal", json=BODY))
    with _as_user(owner):
        _terms(client.post(route + "/quote-decision", json=_decision(quote, "accept")))
        calls = []

        async def lost(*args, **kwargs):
            calls.append(kwargs)
            return {"ok": False, "message": "synthetic timeout"}

        monkeypatch.setattr(payment, "create_custom_delivery_payment_order", lost)
        assert client.post(route + "/payment-checkout", json={}).status_code == 502
        assert client.post(route + "/payment-checkout", json={}).status_code == 409
        assert len(calls) == 1
        start.assert_not_awaited()


def test_stale_or_unverified_cost_and_invalid_estimates_fail_closed(
    client, customization, monkeypatch
):
    owner, start = customization
    admin = _make_user("seller_cost_guard", admin=True)
    _configure(monkeypatch, admin)
    ticket = _create(client, owner)
    route = f"{ENDPOINT}/{ticket['id']}"
    with get_session_factory()() as db:
        rate = (
            db.query(AiModelPrice)
            .filter_by(provider=POLICY["provider"], model=POLICY["model"])
            .one()
        )
        rate.official_synced_at = datetime(2000, 1, 1, tzinfo=UTC)
        db.commit()
    with _as_user(admin):
        response = client.post(route + "/quote-proposal", json=BODY)
        assert response.status_code == 409 and "成本已过期" in response.text
    _configure(monkeypatch, admin)
    with _as_user(admin):
        assert (
            client.post(
                route + "/quote-proposal", json={**BODY, "requested_amount": "NaN"}
            ).status_code
            == 409
        )
        assert client.post(route + "/quote-proposal", json={**BODY, "days": 99}).status_code == 409
        assert (
            client.post(
                route + "/quote-proposal", json={**BODY, "target_margin_bps": -1000}
            ).status_code
            == 422
        )  # Extra body fields cannot override the fixed policy.
    with _as_user(owner):
        assert client.post(route + "/payment-checkout", json={}).status_code == 409
    start.assert_not_awaited()


def test_authenticated_butler_quote_tools_delegate_to_original_sql(
    client, customization, monkeypatch, state
):
    import asyncio
    from unittest.mock import AsyncMock

    from modstore_server import (
        agent_butler_api,
        agent_butler_tools,
        xiaoc_admin_context,
    )
    from modstore_server.custom_delivery_quote_tools import QUOTE_PROPOSE, QUOTE_READ

    owner, start = customization
    admin = _make_user("authorized_quote_agent", admin=True)
    unlisted = _make_user("unlisted_admin", admin=True)
    ticket = _create(client, owner)
    tid = ticket["id"]
    _configure(monkeypatch, admin)
    state["level"] = 5  # Existing life-store gate fixture only, no grade changes.
    monkeypatch.setattr(
        xiaoc_admin_context, "capability_tools_for_user", AsyncMock(return_value=[])
    )
    # Only the base UI-tool selection is stubbed. The market quote dispatch is original.
    monkeypatch.setattr(
        agent_butler_api,
        "_butler_tools_for_user",
        lambda *_: [{"type": "function", "function": {"name": "navigate"}}],
    )

    def names(user):
        tools = asyncio.run(agent_butler_tools._butler_tools_with_capabilities(user, []))
        return {tool["function"]["name"] for tool in tools}

    assert {QUOTE_READ, QUOTE_PROPOSE} <= names(admin)
    assert not {QUOTE_READ, QUOTE_PROPOSE} & names(unlisted)
    assert not {QUOTE_READ, QUOTE_PROPOSE} & names(owner)
    with get_session_factory()() as db:

        def action(user, name, args, request_id="synthetic-request"):
            receipts = []
            page, brief = asyncio.run(
                agent_butler_tools._partition_with_capabilities(
                    [{"name": name, "id": "original-model-call-fixture", "args": args}],
                    user=user,
                    db=db,
                    request_id=request_id,
                    receipts=receipts,
                )
            )
            assert page == [] and brief
            assert len(receipts) == 1
            return receipts[0]["result"]

        assert action(admin, QUOTE_READ, {"ticket_id": tid})["expected_revision"] == 0
        assert action(unlisted, QUOTE_PROPOSE, {"ticket_id": tid, **BODY})["success"] is False
        assert action(admin, QUOTE_PROPOSE, {"ticket_id": tid, **BODY}, "")["success"] is False
        result = action(admin, QUOTE_PROPOSE, {"ticket_id": tid, **BODY})
        assert result["success"] is True
        assert result["quote"]["status"] == "sent" and result["quote"]["amount"] == 412.5
        assert result["expected_revision"] == 1
        # Same model call retry cannot create a new quote revision.
        assert action(admin, QUOTE_PROPOSE, {"ticket_id": tid, **BODY})["success"] is False
        assert action(admin, QUOTE_READ, {"ticket_id": tid})["expected_revision"] == 1
        state["level"] = 1
        assert action(admin, QUOTE_PROPOSE, {"ticket_id": tid, **BODY})["success"] is False
    start.assert_not_awaited()


def test_governed_ticket_classification_survives_policy_removal(client, customization, monkeypatch):
    from modstore_server import customer_service_delivery_payment_api as payment
    from modstore_server.customer_delivery_quote_policy import GOVERNED_QUOTE_SCHEMA
    from modstore_server.customer_service_delivery_models import (
        custom_delivery_commerce_blockers,
        custom_delivery_evidence,
    )

    owner, start = customization
    seller = _make_user("new_quote_policy_seller", admin=True)
    other_admin = _make_user("not_policy_seller", admin=True)
    other_customer = _make_user("not_ticket_customer")
    _configure(monkeypatch, seller)
    ticket = _create(client, owner)
    tid = ticket["id"]
    route = f"{ENDPOINT}/{tid}"
    with get_session_factory()() as db:
        e = custom_delivery_evidence(db.get(CustomerServiceTicket, tid))
        assert e["delivery_terms"]["quote_governance"] == GOVERNED_QUOTE_SCHEMA
        assert "revision" not in e["crm"]["quote"]
    monkeypatch.delenv("MODSTORE_CUSTOM_DELIVERY_QUOTE_POLICY", raising=False)
    from unittest.mock import AsyncMock

    checkout = AsyncMock()
    monkeypatch.setattr(payment, "create_custom_delivery_payment_order", checkout)
    for actor in (seller, other_admin):
        with _as_user(actor):
            assert (
                client.post(
                    route + "/crm",
                    json={
                        "section": "quote",
                        "status": "accepted",
                        "number": "OLD-CRM",
                        "amount": 1,
                    },
                ).status_code
                == 409
            )
            assert (
                client.post(
                    route + "/crm",
                    json={
                        "section": "payment",
                        "status": "paid",
                        "amount": 1,
                        "reference": "fixture",
                    },
                ).status_code
                == 409
            )
    with _as_user(other_customer):
        assert client.post(route + "/payment-checkout", json={}).status_code == 404
    with _as_user(owner):
        assert client.post(route + "/payment-checkout", json={}).status_code == 409
    with get_session_factory()() as db:
        e = custom_delivery_evidence(db.get(CustomerServiceTicket, tid))
        assert e["crm"]["quote"]["status"] == "draft"
        assert e["crm"]["payment"]["status"] == "unpaid"
        assert custom_delivery_commerce_blockers(e)
    checkout.assert_not_awaited()
    start.assert_not_awaited()


def test_source_ticket_without_company_policy_is_governed(client, customization, monkeypatch):
    from modstore_server import customer_service_orchestrator
    from modstore_server.customer_delivery_quote_policy import GOVERNED_QUOTE_SCHEMA
    from modstore_server.models_cs import CustomerServiceMessage

    owner, start = customization
    monkeypatch.delenv("MODSTORE_CUSTOM_DELIVERY_QUOTE_POLICY", raising=False)
    monkeypatch.setenv("MODSTORE_CS_LLM_INTENT", "0")
    monkeypatch.setattr(
        customer_service_orchestrator,
        "_xiaoc_general_reply",
        lambda *_a, **_k: "确认定制需求。",
    )
    _grant_permanent_purchase(owner.id, STANDARD_PLAN_ID)
    with _as_user(owner):
        chat = client.post("/api/customer-service/chat", json={"message": REQUEST["requirements"]})
    assert chat.status_code == 200, chat.text
    with get_session_factory()() as db:
        source = (
            db.query(CustomerServiceMessage)
            .filter_by(session_id=chat.json()["session"]["id"], user_id=owner.id, role="user")
            .one()
            .id
        )
    with _as_user(owner):
        made = client.post(ENDPOINT, json={**REQUEST, "source_message_id": source})
        assert made.status_code == 200, made.text
        route = f"{ENDPOINT}/{made.json()['id']}"
        assert (
            made.json()["custom_delivery"]["delivery_terms"]["quote_governance"]
            == GOVERNED_QUOTE_SCHEMA
        )
        assert client.post(route + "/payment-checkout", json={}).status_code == 409
    with _as_user(_make_user("no_policy_source_seller", admin=True)):
        assert client.post(route + "/quote-proposal", json=BODY).status_code == 409
        assert (
            client.post(
                route + "/crm",
                json={
                    "section": "quote",
                    "status": "accepted",
                    "number": "OLD-CRM",
                    "amount": 1,
                },
            ).status_code
            == 409
        )
    start.assert_not_awaited()


@pytest.mark.parametrize(
    "daily,initial,counter,final",
    [
        ("100", 999, "1", 999),
        ("500", 1195.30, "1", 1128.89),
        ("500", 1195.30, "1150", 1150),
        ("2500", 5901.18, "1", 5573.34),
        ("501", 2036, "1", 1913.84),
        ("disabled", None, None, None),
    ],
)
def test_one_chat_turn_creates_employee_order(
    client, customization, monkeypatch, daily, initial, counter, final
):
    from modstore_server.services import llm

    owner, start = customization
    _grant_permanent_purchase(owner.id, STANDARD_PLAN_ID)
    admin = _make_user("auto_quote_seller", admin=True)
    _configure(monkeypatch, admin)
    monkeypatch.setenv(
        "MODSTORE_CUSTOM_DELIVERY_QUOTE_POLICY",
        json.dumps(
            {
                **POLICY,
                "authorized_market_admin_ids": [admin.id],
                **({"autonomous_employee": "uncapped_v1"} if daily != "disabled" else {}),
                "labor_per_day_cny": daily if daily != "disabled" else "100",
                "valid_hours": 72,
                "target_margin_bps": 5000 if daily == "501" else 1500,
                "minimum_margin_bps": 1000,
                "maximum_discount_bps": 600,
            }
        ),
    )
    outcome = "按窑号汇总每班釉料损耗并列出批次差异"
    message = "请给我们开发一名专属窑炉核算员工，现有员工都无法" + outcome

    async def classify(*args, **kwargs):
        assert args[2][-1]["content"] == message
        return {
            "ok": True,
            "content": json.dumps(
                dict(
                    intent="custom_employee",
                    disposition="actionable",
                    reason="专属核算",
                    effort={"days": 2, "input_k": 8, "output_k": 4},
                    evidence_excerpt=outcome,
                )
            ),
        }

    monkeypatch.setenv("MODSTORE_CS_LLM_INTENT", "1")
    monkeypatch.setattr(llm, "resolve_platform_bench_llm", lambda: ("fixture", "fixture"))
    monkeypatch.setattr(llm, "chat_dispatch_via_platform_only", classify)
    with _as_user(owner):
        response = client.post("/api/customer-service/chat", json={"message": message})
        assert response.status_code == 200, response.text
        (order,) = client.get(ENDPOINT).json()["items"]
    assert order["ticket_no"] in response.json()["message"]["content"]
    assert order["custom_delivery"]["kind"] == "employee"
    assert order["custom_delivery"]["acceptance_criteria"] == outcome
    assert order["custom_delivery"]["requirements"] == message
    start.assert_not_awaited()

    quote = order["custom_delivery"]["crm"]["quote"]
    if initial is None:
        assert quote["status"] == "draft" and "报价待核实" in response.json()["message"]["content"]
        return
    assert quote["amount"] == initial
    assert (
        datetime.fromisoformat(quote["valid_until"]) - datetime.fromisoformat(quote["updated_at"])
    ).total_seconds() == 72 * 3600
    assert f"{initial:.2f}" in response.json()["message"]["content"]
    if daily == "501":
        from modstore_server.customer_delivery_quote_policy import governed_quote

        with get_session_factory()() as db:
            ticket = db.get(CustomerServiceTicket, order["id"])
            higher = governed_quote(
                db,
                ticket,
                json.loads(ticket.evidence_json),
                actor_market_user_id=admin.id,
                revision=2,
                days=2,
                input_k=8,
                output_k=4,
                requested_amount="6000",
                now=datetime.now(UTC),
            )
            assert higher["amount"] == 6000
    route = f"{ENDPOINT}/{order['id']}/quote-decision"
    decision = {"revision": 1, "terms_sha256": quote["terms_sha256"], "action": "counter"}
    with _as_user(owner):
        revised = client.post(route, json={**decision, "counter_amount": counter})
        assert revised.status_code == 200, revised.text
        offer = revised.json()["custom_delivery"]["crm"]["quote"]
        assert offer["amount"] == final
        assert offer["revision"] == 2 and offer["status"] == "sent"
        assert client.post(route, json={**decision, "action": "accept"}).status_code == 409
        accepted = client.post(
            route, json={"revision": 2, "terms_sha256": offer["terms_sha256"], "action": "accept"}
        )
        assert accepted.json()["custom_delivery"]["crm"]["quote"]["status"] == "accepted"
    start.assert_not_awaited()
