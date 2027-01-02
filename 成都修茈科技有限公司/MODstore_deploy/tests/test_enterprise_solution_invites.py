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
                user.id,
                {"Authorization": "Bearer " + create_access_token(user.id, name)},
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
            {
                "employee_id": CUSTOMER,
                "parent_run_id": "service-parent",
                "child_run_id": "service-test",
            },
            {"review": {"scope": "核对清单", "acceptance": "主管验收", "dependencies": "样例"}},
            {
                "employee_id": PARTNER,
                "parent_run_id": "partner-parent",
                "child_run_id": "partner-test",
                "assessment": "先验证一张表",
            },
        ):
            res = client.post(url, headers=key, json={**request, **progress})
            assert res.status_code == 200, res.text

    return client, sid, auth, sf, receive


@pytest.mark.parametrize(
    ("failure", "message", "reason"),
    [
        (
            api.WorkflowTooLarge,
            "方案草稿暂不可用，请核对需求范围或分阶段规划。",
            "solution_scope_review_required",
        ),
        (
            api.solution_advisor_catalog.CatalogLookupUnavailable,
            "商品目录暂不可用，请稍后重试。",
            "solution_catalog_unavailable",
        ),
    ],
)
def test_admin_draft_failure_preserves_case_without_exposing_exception(
    business, monkeypatch, caplog, failure, message, reason
):
    client, sid, auth, sf, receive = business
    receive()
    with sf() as db:
        lead = db.get(LandingContactSubmission, sid)
        original = lead.message, lead.meta_json
        assert db.get(EnterpriseSolution, sid) is None

    def unavailable(*args, **kwargs):
        raise failure("PRIVATE internal provider and database details")

    monkeypatch.setattr(api.solution_advisor_catalog, "build_solution_manifest", unavailable)
    response = client.get(f"{ROOT}/admin/{sid}", headers=auth["admin"][1])
    assert response.status_code == 200
    result = response.json()
    assert result["ok"] is True and result["manifest_draft"] is None
    assert result["manifest_draft_error"] == message
    assert result["reception"]["status"] == "assessed"
    assert result["reception"]["requirements"] == original[0]
    assert "PRIVATE" not in response.text + caplog.text
    records = [
        record
        for record in caplog.records
        if record.message == "Enterprise solution draft unavailable"
    ]
    assert records and records[-1].submission_id == sid
    assert records[-1].reason_code == reason
    assert records[-1].exception_type == failure.__name__
    assert records[-1].exc_info is None
    with sf() as db:
        lead = db.get(LandingContactSubmission, sid)
        assert (lead.message, lead.meta_json) == original
        assert db.get(EnterpriseSolution, sid) is None


def test_parallel_intake_receipt_stays_separate_from_formal_handoff(business):
    from modstore_server.solution_reception import _original, solution_followup_fields

    client, sid, auth, sf, _ = business
    url = f"/api/internal/solution-receptions/{sid}/progress"
    with sf() as db:
        _, source, _ = _original(db, sid)
        assert solution_followup_fields(db, sid) == []
        lead = db.get(LandingContactSubmission, sid)
        # A reviewed plan and the later confirmed questionnaire are separate inputs.
        form = "\n".join(
            (
                "【修茈科技 · 客户需求问卷】",
                "■ 现在怎么做事",
                "流程步骤：核对两张表",
                "再由财务确认",
                "■ 联系方式",
                "邮箱：private@example.invalid",
                "■ 时间与对接",
                "系统对接：金蝶",
            )
        )
        lead.meta_json = json.dumps({"privacy_agreed": True, "questionnaire": form})
        db.commit()
    headers = {"X-Internal-Api-Key": "enterprise-test-internal"}
    intake = {
        "actor": "a" * 64,
        "employee_id": PARTNER,
        "parent_run_id": "intake-parent",
        "child_run_id": "intake-child",
        "requirements_sha256": source["requirements_sha256"],
        "missing_fields": ["schedule", "sample"],
        "include_intake": True,
    }
    from modstore_server.production_line_business import _digest

    confirmed = {"流程步骤": "核对两张表\n再由财务确认", "系统对接": "金蝶"}
    intake["questionnaire_sha256"] = _digest(confirmed)
    assert client.post(url, json=intake).status_code in (401, 403)
    for invalid in (
        {"employee_id": CUSTOMER},
        {"missing_fields": ["sample", "sample"]},
        {"requirements_sha256": "0" * 64},
        {"child_run_id": "intake-parent"},
    ):
        assert client.post(url, headers=headers, json={**intake, **invalid}).status_code == 409
    state = client.post(url, headers=headers, json=intake).json()
    assert state["status"] == "service" and not state["customer_service_run_id"]
    assert state["confirmed_questionnaire"] == {
        "流程步骤": "核对两张表\n再由财务确认",
        "系统对接": "金蝶",
    }
    assert state["service_questionnaire"] == confirmed
    legacy_read = client.post(url, headers=headers, json={"actor": "a" * 64}).json()
    assert legacy_read["service_questionnaire"] == confirmed
    assert (
        state["known_fields"] == ["integration"]
        and state["intake_requirements"] == "交付销售核对清单"
    )
    assert "private@example.invalid" not in json.dumps(state, ensure_ascii=False)
    assert client.post(url, headers=headers, json=intake).json() == state
    with sf() as db:
        assert solution_followup_fields(db, sid) == ["schedule", "sample"]
    assert (
        client.post(
            url, headers=headers, json={**intake, "child_run_id": "other-child"}
        ).status_code
        == 409
    )
    assert (
        client.post(
            url, headers=headers, json={**intake, "missing_fields": None, "employee_id": CUSTOMER}
        ).status_code
        == 409
    )
    assert client.post(url, headers=headers, json={**intake, "actor": "b" * 64}).status_code == 409
    assert (
        client.post(
            url, headers=headers, json={**intake, "missing_fields": None, "assessment": "方案"}
        ).status_code
        == 409
    )
    with sf.begin() as db:
        lead = db.get(LandingContactSubmission, sid)
        lead.meta_json = json.dumps(
            {"privacy_agreed": True, "questionnaire": form.replace("金蝶", "变更值")}
        )
    updated = client.post(
        url, headers=headers, json={"actor": "a" * 64, "include_intake": True}
    ).json()
    assert updated["confirmed_questionnaire"] == state["confirmed_questionnaire"]
    admin_view = client.get(f"{ROOT}/admin/{sid}", headers=auth["admin"][1]).json()
    assert admin_view["reception"]["confirmed_questionnaire"] == state["confirmed_questionnaire"]
    service = {
        **intake,
        "employee_id": CUSTOMER,
        "missing_fields": None,
        "parent_run_id": "service-parent",
        "child_run_id": "service-child",
    }
    assert (
        client.post(url, headers=headers, json={**service, "questionnaire_sha256": ""}).status_code
        == 409
    )
    assert (
        client.post(
            url, headers=headers, json={**service, "questionnaire_sha256": "0" * 64}
        ).status_code
        == 409
    )
    assert client.post(url, headers=headers, json=service).json()["status"] == "awaiting_review"
    ready = client.post(
        url,
        headers=headers,
        json={
            "actor": "a" * 64,
            "include_intake": True,
            "review": {"scope": "试点", "acceptance": "对账通过", "dependencies": "样例"},
        },
    ).json()
    assert (
        ready["status"] == "partner"
        and ready["brief_questionnaire"] == state["confirmed_questionnaire"]
    )


def test_existing_service_claim_keeps_original_task_input_after_parallel_upgrade(business):
    client, sid, _, sf, _ = business
    url = f"/api/internal/solution-receptions/{sid}/progress"
    headers = {"X-Internal-Api-Key": "enterprise-test-internal"}
    actor = {"actor": "b" * 64}
    with sf.begin() as db:
        lead = db.get(LandingContactSubmission, sid)
        lead.meta_json = json.dumps(
            {
                "privacy_agreed": True,
                "questionnaire": "【修茈科技 · 客户需求问卷】\n■ 时间与对接\n系统对接：ERP",
            }
        )
    original = client.post(url, headers=headers, json=actor).json()
    upgraded = client.post(url, headers=headers, json={**actor, "include_intake": True}).json()
    assert original["service_questionnaire"] is None and upgraded["service_questionnaire"] is None
    assert upgraded["confirmed_questionnaire"] == {"系统对接": "ERP"}
    service = {
        **actor,
        "employee_id": CUSTOMER,
        "parent_run_id": "old-parent",
        "child_run_id": "old-child",
        "requirements_sha256": original["requirements_sha256"],
    }
    assert client.post(url, headers=headers, json=service).json()["status"] == "awaiting_review"


def approval(owner):
    return {
        "market_user_id": owner,
        "enterprise_subject_id": SUBJECT,
        "approved": True,
        "summary": "核对试点方案",
        "delivery_scope": "交付一份可验收的销售核对清单",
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
        ticket = CustomerServiceTicket(
            user_id=owner_id,
            intent="custom_delivery",
            ticket_no="T-FIXTURE",
            session_id=session.id,
            evidence_json=json.dumps(evidence),
        )
        db.add(ticket)
        db.flush()
        ticket_id = ticket.id
    unpriced = client.post(base + "/approve", headers=admin, json=approval(owner_id)).json()["plan"]
    assert unpriced["pricing_status"] == "pending_quote"
    assert client.post(base + "/invite", headers=admin).status_code == 200
    claim = f"{ROOT}/{sid}/accept"
    initial_code = client.post(
        claim,
        headers=owner,
        json={"accepted": True, "approval_digest": unpriced["approval_digest"]},
    ).json()["code"]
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
    assert (
        client.post(
            base + "/approve", headers=admin, json={**body, "delivery_scope": "改了范围"}
        ).status_code
        == 409
    )
    original = client.post(base + "/approve", headers=admin, json=body).json()["plan"]
    assert original["status"] == "approved"
    assert (
        client.post(
            ROOT + "/redeem",
            headers=owner,
            json={"code": initial_code, "workspace_life_id": str(uuid4())},
        ).status_code
        == 409
    )
    assert original["pricing_summary"] == "Q-FIXTURE · CNY 123.45"
    assert original["pricing_status"] == "verified_quote"
    assert original["acceptance_criteria"] == "主管验收"
    assert client.post(base + "/invite", headers=admin).status_code == 200
    assert (
        client.get(ROOT + "/offers", headers=owner).json()["plans"][0]["pricing_summary"]
        == original["pricing_summary"]
    )
    claim = f"{ROOT}/{sid}/accept"
    old_code = client.post(
        claim,
        headers=owner,
        json={"accepted": True, "approval_digest": original["approval_digest"]},
    ).json()["code"]
    for broken in (
        "historical-invalid-json",
        "[]",
        json.dumps({**evidence, "crm": {"quote": {**quote, "amount": "NaN"}}}),
    ):
        with sf.begin() as db:
            db.get(CustomerServiceTicket, ticket_id).evidence_json = broken
        unreadable = client.get(ROOT + "/offers", headers=owner).json()["plans"][0]
        assert (
            unreadable["status"] == "awaiting_quote_review" and "pricing_summary" not in unreadable
        )
    with sf.begin() as db:
        quote["amount"] = 200
        db.get(CustomerServiceTicket, ticket_id).evidence_json = json.dumps(evidence)
    current = client.get(ROOT + "/offers", headers=owner).json()["plans"][0]
    assert current["status"] == "awaiting_quote_review" and "pricing_summary" not in current
    assert client.get(ROOT + "/queue/0", headers=admin).json()["items"] == [
        {"audit_code": f"XC-{sid:06d}", "stage": "awaiting_quote_review"}
    ]
    assert (
        client.post(
            claim,
            headers=owner,
            json={
                "accepted": True,
                "approval_digest": original["approval_digest"],
                "replace_code": True,
            },
        ).status_code
        == 409
    )
    redeem = {"code": old_code, "workspace_life_id": str(uuid4())}
    assert client.post(ROOT + "/redeem", headers=owner, json=redeem).status_code == 409
    assert client.post(base + "/invite", headers=admin).status_code == 409
    pending = client.post(base + "/approve", headers=admin, json=approval(owner_id)).json()["plan"]
    assert (
        pending["pricing_status"] == "pending_quote"
        and pending["approval_digest"] != unpriced["approval_digest"]
    )
    assert (
        client.post(base + "/approve", headers=admin, json=approval(owner_id)).json()["plan"]
        == pending
    )
    replacement = client.post(base + "/approve", headers=admin, json=body).json()["plan"]
    assert (
        replacement["status"] == "approved"
        and replacement["pricing_summary"] == "Q-FIXTURE · CNY 200.00"
    )
    assert replacement["approval_digest"] != original["approval_digest"]
    assert client.post(base + "/invite", headers=admin).status_code == 200
    assert (
        client.post(
            claim,
            headers=owner,
            json={"accepted": True, "approval_digest": original["approval_digest"]},
        ).status_code
        == 409
    )
    assert client.post(ROOT + "/redeem", headers=owner, json=redeem).status_code == 409
    redeem["code"] = client.post(
        claim,
        headers=owner,
        json={"accepted": True, "approval_digest": replacement["approval_digest"]},
    ).json()["code"]
    assert client.post(ROOT + "/redeem", headers=owner, json=redeem).status_code == 200
    with sf() as db:
        from modstore_server.db.work_orders import WorkOrderEvent

        revisions = (
            db.query(WorkOrderEvent)
            .filter_by(wo_id=replacement["work_order_no"], event="quote_revised")
            .order_by(WorkOrderEvent.id)
            .all()
        )
        assert len(revisions) == 3
        assert json.loads(revisions[0].ref)["previous_digest"] == unpriced["approval_digest"]
        audit = json.loads(revisions[1].ref)
        assert (
            audit["previous_digest"] == original["approval_digest"]
            and audit["new_digest"] == pending["approval_digest"]
        )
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
    replacement = client.post(base + "/approve", headers=admin, json=approval(owner_id)).json()[
        "plan"
    ]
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
    assert (
        client.post(base + "/approve", headers=admin, json={**data, "approved": False}).status_code
        == 422
    )
    assert (
        client.post(
            base + "/approve", headers=admin, json={**data, "enterprise_subject_id": "unrelated"}
        ).status_code
        == 403
    )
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
    assert (
        client.post(claim, headers=owner, json={**accept, "approval_digest": "0" * 64}).status_code
        == 409
    )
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
    assert (
        client.post(ROOT + "/redeem", headers=owner, json={**query, "code": old}).status_code == 409
    )
    assert (
        client.post(ROOT + "/redeem", headers=other, json={**query, "code": code}).status_code
        == 409
    )
    assert client.get(ROOT + "/mine", headers=owner, params=query).json()["plans"] == []
    with ThreadPoolExecutor(2) as pool:
        results = list(
            pool.map(
                lambda _: client.post(
                    ROOT + "/redeem", headers=owner, json={**query, "code": code}
                ),
                range(2),
            )
        )
    assert sorted(r.status_code for r in results) == [200, 409]
    restored = client.get(ROOT + "/mine", headers=owner, params=query).json()["plans"]
    assert len(restored) == 1 and restored[0]["work_order_no"] == plan["work_order_no"]
    assert restored[0]["workspace_life_id"] == workspace
    assert client.get(ROOT + "/mine", headers=other, params=query).json()["plans"] == []
    assert (
        client.get(
            ROOT + "/mine", headers=owner, params={"workspace_life_id": str(uuid4())}
        ).json()["plans"]
        == []
    )
    assert client.post(base + "/revoke", headers=admin).status_code == 409
    with sf() as db:
        db.get(User, owner_id).account_state = "suspended"
        db.commit()
    assert client.get(ROOT + "/mine", headers=owner, params=query).json()["plans"] == []


@pytest.mark.parametrize("missing_expiry", [False, True], ids=["expired", "missing-expiry"])
def test_expired_revoked_and_ineligible_invitations(business, missing_expiry):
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
        row.expires_at = None if missing_expiry else datetime.now(UTC) - timedelta(seconds=2)
        db.commit()
    assert client.post(ROOT + "/redeem", headers=owner, json=params).status_code == 409
    assert client.post(base + "/invite", headers=admin).json()["plan"]["status"] == "authorized"
    code = client.post(claim, headers=owner, json=accept).json()["code"]
    assert client.post(base + "/revoke", headers=admin).json()["plan"]["status"] == "revoked"
    assert client.post(claim, headers=owner, json=accept).status_code == 409
    assert (
        client.post(ROOT + "/redeem", headers=owner, json={**params, "code": code}).status_code
        == 409
    )
    client.post(base + "/invite", headers=admin)
    code = client.post(claim, headers=owner, json=accept).json()["code"]
    with sf() as db:
        db.get(User, owner_id).is_enterprise = False
        db.commit()
    assert (
        client.post(ROOT + "/redeem", headers=owner, json={**params, "code": code}).status_code
        == 403
    )


def test_manifest_revision_requires_review_and_fresh_invitation(business, monkeypatch):
    client, sid, auth, _, receive = business
    owner_id, owner = auth["owner"]
    admin = auth["admin"][1]
    base = f"{ROOT}/admin/{sid}"
    ready = {
        "kind": "system",
        "status": "ready",
        "name": "库存系统",
        "package_id": "inventory",
        "version": "1.0.0",
        "sha256": "a" * 64,
    }
    pending = {"kind": "custom", "status": "pending_custom", "name": "对接客户仓库"}
    draft = {"steps": [{"action": "核对库存", "items": [ready, pending]}]}

    def generate(db, requirements, *, owner_id):
        assert requirements == "交付销售核对清单" and owner_id == auth["owner"][0]
        return draft

    monkeypatch.setattr(api.solution_advisor_catalog, "build_solution_manifest", generate)
    receive()
    assert client.get(base, headers=admin).json()["manifest_draft"] == draft
    data = {**approval(owner_id), "manifest": draft}
    forged = {
        "steps": [{"action": "核对库存", "items": [{**ready, "package_id": "private-elsewhere"}]}]
    }
    assert (
        client.post(base + "/approve", headers=admin, json={**data, "manifest": forged}).status_code
        == 409
    )
    malicious = {
        "steps": [{"action": "核对库存", "items": [{**pending, "package_id": "private-elsewhere"}]}]
    }
    assert (
        client.post(
            base + "/approve", headers=admin, json={**data, "manifest": malicious}
        ).status_code
        == 422
    )
    plan = client.post(base + "/approve", headers=admin, json=data).json()["plan"]
    assert plan["manifest"] == draft
    assert client.post(base + "/invite", headers=admin).status_code == 200
    claim = f"{ROOT}/{sid}/accept"
    first = client.post(
        claim, headers=owner, json={"accepted": True, "approval_digest": plan["approval_digest"]}
    ).json()
    assert first["plan"]["manifest"] == draft
    ready["sha256"] = "b" * 64
    assert client.post(base + "/approve", headers=admin, json=data).status_code == 409
    changed = {**data, "expected_approval_digest": plan["approval_digest"]}
    updated = client.post(base + "/approve", headers=admin, json=changed).json()["plan"]
    assert updated["approval_digest"] != plan["approval_digest"]
    assert updated["manifest"] == draft and updated["status"] == "approved"
    assert (
        client.post(
            ROOT + "/redeem",
            headers=owner,
            json={"code": first["code"], "workspace_life_id": str(uuid4())},
        ).status_code
        == 409
    )
    assert client.post(base + "/invite", headers=admin).status_code == 200
    assert (
        client.post(
            claim,
            headers=owner,
            json={"accepted": True, "approval_digest": plan["approval_digest"]},
        ).status_code
        == 409
    )


def test_configuration_report_checks_workspace_manifest_and_idempotency(business, monkeypatch):
    from modstore_server.db.work_orders import WorkOrderEvent

    client, sid, auth, sf, receive = business
    owner_id, owner = auth["owner"]
    admin, other = auth["admin"][1], auth["other"][1]
    base = f"{ROOT}/admin/{sid}"
    draft = {
        "steps": [
            {
                "action": "导入销售记录",
                "items": [
                    {
                        "kind": "industry",
                        "status": "ready",
                        "name": "销售登记",
                        "package_id": "sales-register",
                        "version": "2.1",
                        "sha256": "b" * 64,
                    },
                    {"kind": "custom", "status": "pending_custom", "name": "定制校验"},
                ],
            }
        ]
    }
    monkeypatch.setattr(
        api.solution_advisor_catalog, "build_solution_manifest", lambda *_, **kw: draft
    )
    receive()
    plan = client.post(base + "/approve", headers=admin, json=approval(owner_id)).json()["plan"]
    assert plan["manifest"] == draft
    assert client.post(base + "/invite", headers=admin).status_code == 200
    claim = f"{ROOT}/{sid}/accept"
    workspace = str(uuid4())
    code = client.post(
        claim, headers=owner, json={"accepted": True, "approval_digest": plan["approval_digest"]}
    ).json()["code"]
    report = {
        "workspace_life_id": workspace,
        "approval_digest": plan["approval_digest"],
        "receipt_id": str(uuid4()),
        "items": [
            {"step_index": 0, "item_index": 0, "status": "failed", "detail": "此版本尚未安装"},
            {"step_index": 0, "item_index": 1, "status": "pending_custom", "detail": "有待定制"},
        ],
    }
    url = f"{ROOT}/{sid}/receipt"
    assert client.post(url, headers=owner, json=report).status_code == 409
    assert (
        client.post(
            ROOT + "/redeem", headers=owner, json={"code": code, "workspace_life_id": workspace}
        ).json()["plan"]["manifest"]
        == draft
    )
    assert client.post(url, headers=other, json=report).status_code == 404
    assert (
        client.post(
            url, headers=owner, json={**report, "workspace_life_id": str(uuid4())}
        ).status_code
        == 409
    )
    assert (
        client.post(url, headers=owner, json={**report, "approval_digest": "f" * 64}).status_code
        == 409
    )
    for invalid in (
        report["items"][:1],
        list(reversed(report["items"])),
        [report["items"][0], {**report["items"][1], "status": "verified"}],
        [report["items"][1], report["items"][1]],
    ):
        assert client.post(url, headers=owner, json={**report, "items": invalid}).status_code == 422
    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(lambda _: client.post(url, headers=owner, json=report), range(2)))
    assert [r.status_code for r in responses] == [200, 200]
    assert responses[0].json() == responses[1].json()
    first_receipt = responses[0].json()["receipt"]
    changed_items = [
        {**report["items"][0], "status": "verified", "detail": "已核对本机版本与摘要"},
        report["items"][1],
    ]
    assert (
        client.post(url, headers=owner, json={**report, "items": changed_items}).status_code == 409
    )
    # A different report based on an old read cannot supersede a newer observation.
    assert (
        client.post(
            url,
            headers=owner,
            json={
                **report,
                "receipt_id": str(uuid4()),
                "items": changed_items,
            },
        ).status_code
        == 409
    )
    next_report = {
        **report,
        "receipt_id": str(uuid4()),
        "items": changed_items,
        "previous_receipt_id": first_receipt["receipt_id"],
    }
    assert client.post(url, headers=owner, json=next_report).status_code == 409
    monkeypatch.setattr(
        api,
        "workspace_package_rights",
        lambda *_: {
            "package_access": {"sales-register": True},
            "package_install_modes": {"sales-register": "workspace"},
        },
    )
    latest = client.post(url, headers=owner, json=next_report).json()["receipt"]
    assert latest["items"] == changed_items
    assert client.post(url, headers=owner, json=report).json()["receipt"] == first_receipt
    assert client.get(base, headers=admin).json()["plan"]["configuration_receipt"] == latest
    assert (
        client.get(ROOT + "/offers", headers=owner).json()["plans"][0]["configuration_receipt"]
        == latest
    )
    assert (
        client.get(ROOT + "/mine", headers=owner, params={"workspace_life_id": workspace}).json()[
            "plans"
        ][0]["configuration_receipt"]
        == latest
    )
    with sf() as db:
        events = (
            db.query(WorkOrderEvent)
            .filter_by(wo_id=plan["work_order_no"], event="config_report")
            .all()
        )
        assert len(events) == 2


def test_workspace_package_access_rechecks_price_refund_and_catalog_pin(
    business, tmp_path, monkeypatch, signing_key
):
    import hashlib
    import zipfile

    from app.infrastructure.mods.package_signing import sign_members

    from modstore_server.models import CatalogItem, Entitlement, Purchase

    client, sid, auth, sf, receive = business
    owner_id, owner = auth["owner"]
    admin = auth["admin"][1]
    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path))
    (tmp_path / "files").mkdir()
    path = tmp_path / "files" / "sale.xcmod"
    package = {
        "id": "sales-review",
        "version": "1.0.0",
        "name": "销售核对清单",
        "artifact": "mod",
        "mod_category": "system",
        "public_listing": True,
    }
    manifest = json.dumps(package).encode()
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", manifest)
        archive.writestr(
            "META-INF/signature.json",
            sign_members([("manifest.json", manifest)], package, signing_key),
        )
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    record = {**package, "sha256": sha, "stored_filename": path.name}
    (tmp_path / "packages.json").write_text(json.dumps({"packages": [record]}), encoding="utf-8")
    with sf.begin() as db:
        row = CatalogItem(
            pkg_id=package["id"],
            version=package["version"],
            name=package["name"],
            artifact="mod",
            price=80,
            stored_filename=path.name,
            sha256=sha,
            compliance_status="approved",
            is_public=True,
        )
        db.add(row)
        db.flush()
        cid = row.id
    receive()
    base = f"{ROOT}/admin/{sid}"
    plan = client.post(base + "/approve", headers=admin, json=approval(owner_id)).json()["plan"]
    ready = plan["manifest"]["steps"][0]["items"][0]
    assert ready["package_id"] == "sales-review"
    assert "package_access" not in plan
    assert client.post(base + "/invite", headers=admin).status_code == 200
    before_accept = client.get(ROOT + "/offers", headers=owner).json()["plans"][0]
    assert before_accept["package_access"] == {"sales-review": False}
    assert before_accept["package_install_modes"] == {"sales-review": "market_managed"}
    code = client.post(
        f"{ROOT}/{sid}/accept",
        headers=owner,
        json={"accepted": True, "approval_digest": plan["approval_digest"]},
    ).json()["code"]
    ws = {"workspace_life_id": str(uuid4())}
    assert client.post(ROOT + "/redeem", headers=owner, json={**ws, "code": code}).json()["plan"][
        "package_access"
    ] == {"sales-review": False}

    def allowed():
        return client.get(ROOT + "/mine", headers=owner, params=ws).json()["plans"][0][
            "package_access"
        ]["sales-review"]

    with sf.begin() as db:
        db.add(Purchase(user_id=auth["other"][0], catalog_id=cid, amount=80))
    assert allowed() is False
    with sf.begin() as db:
        db.add(Purchase(user_id=owner_id, catalog_id=cid, amount=80))
    assert allowed() is True
    current = client.get(ROOT + "/mine", headers=owner, params=ws).json()["plans"][0]
    assert current["package_install_modes"] == {"sales-review": "market_managed"}
    paid_report = {
        **ws,
        "receipt_id": str(uuid4()),
        "approval_digest": plan["approval_digest"],
        "items": [{"step_index": 0, "item_index": 0, "status": "verified", "detail": "本机已安装"}],
    }
    assert client.post(f"{ROOT}/{sid}/receipt", headers=owner, json=paid_report).status_code == 409
    with sf.begin() as db:
        db.add(
            Entitlement(
                user_id=owner_id, catalog_id=cid, is_active=False, entitlement_type="catalog"
            )
        )
    assert allowed() is False
    with sf.begin() as db:
        db.get(CatalogItem, cid).price = 0
    assert allowed() is True
    free = client.get(ROOT + "/mine", headers=owner, params=ws).json()["plans"][0]
    assert free["package_install_modes"] == {"sales-review": "workspace"}
    assert client.post(f"{ROOT}/{sid}/receipt", headers=owner, json=paid_report).status_code == 200
    with sf.begin() as db:
        db.get(CatalogItem, cid).version = "1.1.0"
    assert allowed() is False
    with sf.begin() as db:
        db.get(CatalogItem, cid).version = "1.0.0"
        db.get(CatalogItem, cid).is_public = False
    assert allowed() is False
    with sf.begin() as db:
        db.get(CatalogItem, cid).is_public = True
    path.write_bytes(b"changed")
    assert allowed() is False


def test_formal_delivery_source(business, monkeypatch):
    from modstore_server import customer_service_delivery_create_api as create
    from modstore_server.account_license_plans import STANDARD_PLAN_ID
    from modstore_server.models_cs import CustomerServiceTicket
    from tests.test_customer_service_api import _grant_permanent_purchase

    client, sid, auth, sf, receive = business
    client.app.include_router(create.router, prefix="/api/customer-service")
    monkeypatch.setattr(create, "_schedule_customer_ticket_incident", lambda _: None)
    uid, owner = auth["owner"]
    admin = auth["admin"][1]
    _grant_permanent_purchase(uid, STANDARD_PLAN_ID)
    _grant_permanent_purchase(auth["other"][0], STANDARD_PLAN_ID)
    data = approval(uid)
    body = dict(
        landing_contact_id=sid,
        kind="module",
        title=data["summary"],
        requirements=data["delivery_scope"],
        acceptance_criteria="主管验收",
    )

    def submit(headers=owner, **changes):
        return client.post(
            "/api/customer-service/custom-deliveries", headers=headers, json={**body, **changes}
        )

    assert submit().status_code in (404, 409)
    receive()
    base = f"{ROOT}/admin/{sid}"
    plan = client.post(base + "/approve", headers=admin, json=data).json()["plan"]
    assert submit().status_code == 409
    assert client.post(base + "/invite", headers=admin).status_code == 200
    assert submit().status_code == 409
    consent = {"accepted": True, "approval_digest": plan["approval_digest"]}
    assert client.post(f"{ROOT}/{sid}/accept", headers=owner, json=consent).status_code == 200
    assert submit().status_code == 409
    assert submit(approval_digest="0" * 64).status_code == 409
    body.update(approval_digest=plan["approval_digest"])
    assert submit(auth["other"][1]).status_code in (403, 404, 409)
    assert submit(requirements="未经授权的额外需求").status_code == 409
    assert submit(acceptance_criteria="未经批准的验收").status_code == 409
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: submit(), range(4)))
    assert all(r.status_code == 200 for r in results), [r.text for r in results]
    number = submit().json()["ticket_no"]
    assert {r.json()["ticket_no"] for r in results} == {number}
    changed = submit(acceptance_criteria="变更验收标准")
    assert changed.status_code == 409 and number in changed.text
    with sf.begin() as db:
        ticket = db.query(CustomerServiceTicket).filter_by(intent="custom_delivery").one()
        evidence = json.loads(ticket.evidence_json)
        assert evidence["prospect_binding"]["approval_digest"] == plan["approval_digest"]
        assert evidence["delivery_terms"]["quote_governance"] and not evidence["runs"]
        db.get(LandingContactSubmission, sid).message += "变更"
    assert submit().status_code == 409
    with sf.begin() as db:
        db.get(LandingContactSubmission, sid).message = "交付销售核对清单"
    assert submit().json()["ticket_no"] == number
    from types import SimpleNamespace
    from modstore_server import customer_service_delivery_crm_api as crm
    from modstore_server import customer_service_delivery_payment_api as payment
    from tests.test_governed_custom_delivery_quote import BODY, _configure, _decision, _terms

    for router in (crm.router, payment.router):
        client.app.include_router(router, prefix="/api/customer-service")
    _configure(monkeypatch, SimpleNamespace(id=auth["admin"][0]))
    route = f"/api/customer-service/custom-deliveries/{results[0].json()['id']}"
    quote = _terms(client.post(route + "/quote-proposal", headers=admin, json=BODY))
    accepted = _terms(
        client.post(route + "/quote-decision", headers=owner, json=_decision(quote, "accept"))
    )
    assert accepted["status"] == "accepted"
    revised = client.post(
        base + "/approve", headers=admin, json={**data, "quote_ticket_id": results[0].json()["id"]}
    )
    assert revised.status_code == 200, revised.text
    revision = revised.json()["plan"]
    assert revision["pricing_status"] == "verified_quote"
    assert submit().status_code == 409
    assert client.post(route + "/payment-checkout", headers=owner, json={}).status_code == 409
    assert client.post(base + "/invite", headers=admin).status_code == 200
    body.update(approval_digest=revision["approval_digest"])
    assert submit().status_code == 409
    consent.update(approval_digest=revision["approval_digest"])
    assert client.post(f"{ROOT}/{sid}/accept", headers=owner, json=consent).status_code == 200
    assert submit(approval_digest=plan["approval_digest"]).status_code == 409
    replay = submit()
    assert replay.status_code == 200 and replay.json()["ticket_no"] == number, replay.text
    from unittest.mock import AsyncMock

    checkout = AsyncMock(return_value={"ok": True, "order_id": "offline-only"})
    monkeypatch.setattr(payment, "create_custom_delivery_payment_order", checkout)
    for _ in range(2):
        result = client.post(route + "/payment-checkout", headers=owner, json={})
        assert result.status_code == 200 and result.json()["order_id"] == "offline-only", (
            result.text
        )
    checkout.assert_awaited_once()
    assert checkout.await_args.kwargs["ticket_no"] == number
    assert client.post(base + "/revoke", headers=admin).status_code == 200
    assert submit().status_code == 409
    assert client.post(route + "/payment-checkout", headers=owner, json={}).status_code == 409
