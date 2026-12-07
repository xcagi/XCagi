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
