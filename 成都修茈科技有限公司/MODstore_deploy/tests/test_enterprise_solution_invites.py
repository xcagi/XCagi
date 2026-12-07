"""Original intake, independent confirmations, workspace-bound one-use invitation."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from modstore_server import enterprise_solution_api as api
from modstore_server import models
from modstore_server.auth_service import create_access_token, verified_email_digest
from modstore_server.db.enterprise_solutions import EnterpriseSolution
from modstore_server.db.identity import LandingContactSubmission, User
from modstore_server.production_line_business import create_prospect_requirement
from modstore_server.solution_reception import CUSTOMER, PARTNER
from modstore_server.solution_reception import router as intake_router

ROOT = "/api/enterprise-solutions"
SUBJECT = "test-enterprise-1"


@pytest.fixture
def business(tmp_path, monkeypatch):
    monkeypatch.setenv("MODSTORE_DB_PATH", str(tmp_path / "enterprise.db"))
    monkeypatch.setenv("MODSTORE_JWT_SECRET", "enterprise-test-jwt-secret-for-local-integration")
    monkeypatch.setenv("XCAGI_MARKET_INTERNAL_API_KEY", "enterprise-test-internal")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    models._engine = None
    models._SessionFactory = None
    models.init_db()
    app = FastAPI()
    app.include_router(api.router)
    app.include_router(intake_router, prefix="/api")
    client = TestClient(app)
    sf = models.get_session_factory()
    with sf() as db:
        auth = {}
        for name in ("admin", "owner", "other"):
            user = User(
                username=name,
                email=f"{name}@example.invalid",
                is_admin=name == "admin",
                verified_email_sha256=verified_email_digest(f"{name}@example.invalid"),
                is_enterprise=True,
                enterprise_subject_id=SUBJECT,
                enterprise_legal_name="年度验收企业",
                enterprise_verified_at=datetime.now(UTC),
                enterprise_verification_sha256="f" * 64,
                password_hash="unused",
            )
            db.add(user)
            db.flush()
            auth[name] = (
                user.id, {"Authorization": "Bearer " + create_access_token(user.id, name)}
            )
        lead = LandingContactSubmission(
            source="solutions",
            name="客户",
            email="owner@example.invalid",
            company="",
            message="交付销售核对清单",
            meta_json=json.dumps({"privacy_agreed": True}),
        )
        db.add(lead)
        db.flush()
        sid = lead.id
        fact = create_prospect_requirement(db, sid)
        db.commit()

    def receive():
        url = f"/api/internal/solution-receptions/{sid}/progress"
        request = {
            "actor": "a" * 64,
            "requirements_sha256": fact["requirements_sha256"],
        }
        key = {"X-Internal-Api-Key": "enterprise-test-internal"}
        for progress in (
            {"employee_id": CUSTOMER, "parent_run_id": "service-parent", "child_run_id": "service-test"},
            {"review": {"scope": "核对清单", "acceptance": "主管验收", "dependencies": "样例"}},
            {"employee_id": PARTNER, "parent_run_id": "partner-parent", "child_run_id": "partner-test",
             "assessment": "先验证一张表"},
        ):
            res = client.post(url, headers=key, json={**request, **progress})
            assert res.status_code == 200, res.text

    return client, sid, auth, sf, receive


def approval(owner):
    return {
        "market_user_id": owner, "enterprise_subject_id": SUBJECT, "approved": True,
        "summary": "核对试点方案", "delivery_scope": "交付一份可验收的销售核对清单",
    }


def test_offer_checks_original_accepted_quote_and_invalidates_stale_display(business):
    from modstore_server.models_cs import CustomerServiceSession, CustomerServiceTicket
    from modstore_server.production_line_business import bind_prospect_to_customer

    client, sid, auth, sf, receive = business
    receive()
    owner_id, owner = auth["owner"]
    admin = auth["admin"][1]
    base = f"{ROOT}/admin/{sid}"
    with sf.begin() as db:
        session = CustomerServiceSession(user_id=owner_id)
        db.add(session)
        db.flush()
        binding = bind_prospect_to_customer(db, db.get(User, owner_id), sid)
        quote = {"status": "draft", "quote_no": "Q-FIXTURE", "currency": "CNY", "amount": 123.45}
        evidence = {"prospect_binding": binding, "crm": {"quote": quote}}
        ticket = CustomerServiceTicket(user_id=owner_id, intent="custom_delivery", ticket_no="T-FIXTURE",
                                       session_id=session.id, evidence_json=json.dumps(evidence))
        db.add(ticket)
        db.flush()
        ticket_id = ticket.id
    unpriced = client.post(base + "/approve", headers=admin, json=approval(owner_id)).json()["plan"]
    assert unpriced["pricing_status"] == "pending_quote"
    assert client.post(base + "/invite", headers=admin).status_code == 200
    claim = f"{ROOT}/{sid}/accept"
    initial_code = client.post(claim, headers=owner, json={"accepted": True, "approval_digest": unpriced["approval_digest"]}).json()["code"]
    body = {**approval(owner_id), "quote_ticket_id": ticket_id}
    assert client.post(base + "/approve", headers=admin, json=body).status_code == 409
    quote["status"] = "accepted"
    with sf.begin() as db:
        db.get(CustomerServiceTicket, ticket_id).evidence_json = json.dumps(
            {**evidence, "prospect_binding": {**binding, "landing_contact_id": sid + 1}}
        )
    assert client.post(base + "/approve", headers=admin, json=body).status_code == 409
    with sf.begin() as db:
        db.get(CustomerServiceTicket, ticket_id).evidence_json = json.dumps(evidence)
    assert client.post(base + "/approve", headers=admin, json={**body, "delivery_scope": "改了范围"}).status_code == 409
    original = client.post(base + "/approve", headers=admin, json=body).json()["plan"]
    assert original["status"] == "approved"
    assert client.post(ROOT + "/redeem", headers=owner, json={"code": initial_code, "workspace_life_id": str(uuid4())}).status_code == 409
    assert original["pricing_summary"] == "Q-FIXTURE · CNY 123.45"
    assert original["pricing_status"] == "verified_quote"
    assert original["acceptance_criteria"] == "主管验收"
    assert client.post(base + "/invite", headers=admin).status_code == 200
    assert client.get(ROOT + "/offers", headers=owner).json()["plans"][0]["pricing_summary"] == original["pricing_summary"]
    claim = f"{ROOT}/{sid}/accept"
    old_code = client.post(claim, headers=owner, json={"accepted": True, "approval_digest": original["approval_digest"]}).json()["code"]
    for broken in ('historical-invalid-json', '[]', json.dumps({**evidence, "crm": {"quote": {**quote, "amount": "NaN"}}})):
        with sf.begin() as db:
            db.get(CustomerServiceTicket, ticket_id).evidence_json = broken
        unreadable = client.get(ROOT + "/offers", headers=owner).json()["plans"][0]
        assert unreadable["status"] == "awaiting_quote_review" and "pricing_summary" not in unreadable
    with sf.begin() as db:
        quote["amount"] = 200
        db.get(CustomerServiceTicket, ticket_id).evidence_json = json.dumps(evidence)
    current = client.get(ROOT + "/offers", headers=owner).json()["plans"][0]
    assert current["status"] == "awaiting_quote_review" and "pricing_summary" not in current
    assert client.get(ROOT + "/queue/0", headers=admin).json()["items"] == [
        {"audit_code": f"XC-{sid:06d}", "stage": "awaiting_quote_review"}
    ]
    assert client.post(claim, headers=owner, json={"accepted": True, "approval_digest": original["approval_digest"], "replace_code": True}).status_code == 409
    redeem = {"code": old_code, "workspace_life_id": str(uuid4())}
    assert client.post(ROOT + "/redeem", headers=owner, json=redeem).status_code == 409
    assert client.post(base + "/invite", headers=admin).status_code == 409
    pending = client.post(base + "/approve", headers=admin, json=approval(owner_id)).json()["plan"]
    assert pending["pricing_status"] == "pending_quote" and pending["approval_digest"] != unpriced["approval_digest"]
    assert client.post(base + "/approve", headers=admin, json=approval(owner_id)).json()["plan"] == pending
    replacement = client.post(base + "/approve", headers=admin, json=body).json()["plan"]
    assert replacement["status"] == "approved" and replacement["pricing_summary"] == "Q-FIXTURE · CNY 200.00"
    assert replacement["approval_digest"] != original["approval_digest"]
    assert client.post(base + "/invite", headers=admin).status_code == 200
    assert client.post(claim, headers=owner, json={"accepted": True, "approval_digest": original["approval_digest"]}).status_code == 409
    assert client.post(ROOT + "/redeem", headers=owner, json=redeem).status_code == 409
    redeem["code"] = client.post(claim, headers=owner, json={"accepted": True, "approval_digest": replacement["approval_digest"]}).json()["code"]
    assert client.post(ROOT + "/redeem", headers=owner, json=redeem).status_code == 200
    with sf() as db:
        from modstore_server.db.work_orders import WorkOrderEvent

        revisions = db.query(WorkOrderEvent).filter_by(wo_id=replacement["work_order_no"], event="quote_revised").order_by(WorkOrderEvent.id).all()
        assert len(revisions) == 3
        assert json.loads(revisions[0].ref)["previous_digest"] == unpriced["approval_digest"]
        audit = json.loads(revisions[1].ref)
        assert audit["previous_digest"] == original["approval_digest"] and audit["new_digest"] == pending["approval_digest"]
        assert json.loads(revisions[2].ref)["new_digest"] == replacement["approval_digest"]
        assert old_code not in str(audit) and "Q-FIXTURE" not in str(audit)

def test_legacy_offer_with_incomplete_reception_needs_fresh_review(business):
    client, sid, auth, sf, receive = business
    receive()
    owner_id, owner = auth["owner"]
    admin = auth["admin"][1]
    base = f"{ROOT}/admin/{sid}"
    unpriced = client.post(base + "/approve", headers=admin, json=approval(owner_id)).json()["plan"]
    assert client.post(base + "/invite", headers=admin).status_code == 200
    with sf.begin() as db:
        db.get(EnterpriseSolution, sid).reception_evidence = '{"review": {"acceptance": []}}'
    broken = client.get(ROOT + "/offers", headers=owner).json()["plans"][0]
    assert broken["status"] == "awaiting_quote_review" and broken["acceptance_criteria"] == ""
    replacement = client.post(base + "/approve", headers=admin, json=approval(owner_id)).json()["plan"]
    assert replacement["approval_digest"] != unpriced["approval_digest"]
    assert replacement["status"] == "approved" and replacement["acceptance_criteria"] == "主管验收"


def test_operator_queue_tracks_the_original_case_without_returning_contact_details(business):
    client, sid, auth, _, receive = business
    _, admin = auth["admin"]
    _, customer = auth["owner"]
    queue = ROOT + "/queue/0"
    assert client.get(queue, headers=customer).status_code == 403
    expected = {"audit_code": f"XC-{sid:06d}", "stage": "received"}
    assert client.get(queue, headers=admin).json() == {"items": [expected], "next": 0}
    receive()
    assert client.get(queue, headers=admin).json()["items"] == [{**expected, "stage": "assessed"}]
    base = f"{ROOT}/admin/{sid}"
    owner_id, _ = auth["owner"]
    assert client.post(base + "/approve", headers=admin, json=approval(owner_id)).status_code == 200
    assert client.get(queue, headers=admin).json()["items"] == [{**expected, "stage": "approved"}]
    assert client.post(base + "/invite", headers=admin).status_code == 200
    assert client.get(queue, headers=admin).json()["items"] == []


def test_login_review_and_owner_bound_confirmation(business):
    client, sid, auth, sf, receive = business
    admin = auth["admin"][1]
    owner_id, owner = auth["owner"]
    other_id, other = auth["other"]
    base = f"{ROOT}/admin/{sid}"
    data = approval(owner_id)
    assert client.post(base + "/approve", json=data).status_code == 401
    assert client.post(base + "/approve", headers=owner, json=data).status_code == 403
    assert client.post(base + "/approve", headers=admin, json=data).status_code == 409
    receive()
    assert client.get(base, headers=admin).json()["reception"]["assessment"]
    assert client.get(base, headers=admin).json()["target"]["market_user_id"] == owner_id
    assert client.post(base + "/approve", headers=admin, json=approval(other_id)).status_code == 409
    assert client.post(base + "/approve", headers=admin, json={**data, "approved": False}).status_code == 422
    assert client.post(base + "/approve", headers=admin, json={**data, "enterprise_subject_id": "unrelated"}).status_code == 403
    plan = client.post(base + "/approve", headers=admin, json=data).json()["plan"]
    assert plan["status"] == "approved" and plan["pricing_status"] == "pending_quote"
    assert client.post(base + "/approve", headers=admin, json=data).json()["plan"] == plan
    assert client.get(ROOT + "/offers", headers=owner).json()["plans"] == []
    accept = {"accepted": True, "approval_digest": plan["approval_digest"]}
    claim = f"{ROOT}/{sid}/accept"
    assert client.post(claim, headers=owner, json=accept).status_code == 409
    assert client.post(base + "/invite", headers=admin).json()["plan"]["status"] == "authorized"
    assert client.get(ROOT + "/offers", headers=other).json()["plans"] == []
    assert client.post(claim, headers=other, json=accept).status_code == 404
    assert client.post(claim, headers=owner, json={**accept, "approval_digest": "0" * 64}).status_code == 409
    assert client.post(claim, headers=owner, json={**accept, "accepted": False}).status_code == 409
    res = client.post(claim, headers=owner, json=accept)
    assert res.headers["cache-control"] == "no-store"
    old = res.json()["code"]
    assert old.startswith("MXE1-") and len(old) == 48
    assert old not in client.get(base, headers=admin).text
    assert old not in client.get(ROOT + "/offers", headers=owner).text
    assert client.post(claim, headers=owner, json=accept).status_code == 409
    code = client.post(claim, headers=owner, json={**accept, "replace_code": True}).json()["code"]
    workspace = str(uuid4())
    query = {"workspace_life_id": workspace}
    assert client.post(ROOT + "/redeem", headers=owner, json={**query, "code": old}).status_code == 409
    assert client.post(ROOT + "/redeem", headers=other, json={**query, "code": code}).status_code == 409
    assert client.get(ROOT + "/mine", headers=owner, params=query).json()["plans"] == []
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: client.post(ROOT + "/redeem", headers=owner, json={**query, "code": code}), range(2)))
    assert sorted(r.status_code for r in results) == [200, 409]
    restored = client.get(ROOT + "/mine", headers=owner, params=query).json()["plans"]
    assert len(restored) == 1 and restored[0]["work_order_no"] == plan["work_order_no"]
    assert restored[0]["workspace_life_id"] == workspace
    assert client.get(ROOT + "/mine", headers=other, params=query).json()["plans"] == []
    assert client.get(ROOT + "/mine", headers=owner, params={"workspace_life_id": str(uuid4())}).json()["plans"] == []
    assert client.post(base + "/revoke", headers=admin).status_code == 409
    with sf() as db:
        db.get(User, owner_id).account_state = "suspended"
        db.commit()
    assert client.get(ROOT + "/mine", headers=owner, params=query).json()["plans"] == []


def test_expired_revoked_and_ineligible_invitations(business):
    client, sid, auth, sf, receive = business
    receive()
    base = f"{ROOT}/admin/{sid}"
    owner_id, owner = auth["owner"]
    admin = auth["admin"][1]
    plan = client.post(base + "/approve", headers=admin, json=approval(owner_id)).json()["plan"]
    client.post(base + "/invite", headers=admin)
    claim = f"{ROOT}/{sid}/accept"
    accept = {"accepted": True, "approval_digest": plan["approval_digest"]}
    code = client.post(claim, headers=owner, json=accept).json()["code"]
    params = {"workspace_life_id": str(uuid4()), "code": code}
    with sf() as db:
        row = db.get(EnterpriseSolution, sid)
        assert row.code_hash != code and len(row.code_hash) == 64
        row.expires_at = datetime.now(UTC) - timedelta(seconds=2)
        db.commit()
    assert client.post(ROOT + "/redeem", headers=owner, json=params).status_code == 409
    assert client.post(base + "/invite", headers=admin).json()["plan"]["status"] == "authorized"
    code = client.post(claim, headers=owner, json=accept).json()["code"]
    assert client.post(base + "/revoke", headers=admin).json()["plan"]["status"] == "revoked"
    assert client.post(claim, headers=owner, json=accept).status_code == 409
    assert client.post(ROOT + "/redeem", headers=owner, json={**params, "code": code}).status_code == 409
    client.post(base + "/invite", headers=admin)
    code = client.post(claim, headers=owner, json=accept).json()["code"]
    with sf() as db:
        db.get(User, owner_id).is_enterprise = False
        db.commit()
    assert client.post(ROOT + "/redeem", headers=owner, json={**params, "code": code}).status_code == 403
