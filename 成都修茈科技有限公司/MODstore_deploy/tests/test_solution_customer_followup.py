"""Answer verified staff questions on the original consented order."""

import json
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import select

from modstore_server.db.identity import LandingContactSubmission, User
from modstore_server.db.work_orders import WorkOrderEvent
from modstore_server.solution_reception import PARTNER
from tests.test_enterprise_solution_invites import ROOT
from tests.test_enterprise_solution_invites import business as business


def test_questions_need_scoped_receipt_and_customer_identity(business):
    client, sid, auth, sf, _ = business
    path = f"{ROOT}/{sid}/followup"
    owner_id, owner = auth["owner"]
    body = {"answers": {"schedule": "下季度安排试点"}}
    assert client.get(path).status_code == 401
    assert client.get(path, headers=auth["other"][1]).status_code == 404
    assert client.get(path, headers=auth["admin"][1]).status_code == 404
    assert client.get(path, headers=owner).json() == {
        "status": "waiting",
        "fields": [],
        "answers": {},
    }
    assert client.post(path, headers=owner, json=body).status_code == 409
    progress = f"/api/internal/solution-receptions/{sid}/progress"
    internal = {"X-Internal-Api-Key": "enterprise-test-internal"}
    actor = {"actor": "a" * 64, "include_intake": True}
    original = client.post(progress, headers=internal, json=actor).json()
    receipt = {
        **actor,
        "employee_id": PARTNER,
        "requirements_sha256": original["requirements_sha256"],
        "parent_run_id": "partner-parent",
        "child_run_id": "partner-intake",
        "missing_fields": ["schedule"],
    }
    assert client.post(progress, json=receipt).status_code == 403
    assert client.post(progress, headers=internal, json=receipt).status_code == 200
    view = client.get(path, headers=owner)
    assert view.json() == {"status": "questions", "fields": ["schedule"], "answers": {}}
    assert view.headers["cache-control"] == "no-store"
    assert (
        client.post(path, headers=owner, json={"answers": {"sample": "另一项"}}).status_code == 409
    )
    assert client.post(path, headers=owner, json={"answers": {"schedule": " "}}).status_code == 422
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: client.post(path, headers=owner, json=body), range(2)))
    assert all(
        result.status_code == 200 and result.json()["answers"] == body["answers"]
        for result in results
    )
    assert (
        client.post(path, headers=owner, json={"answers": {"schedule": "另一个答案"}}).status_code
        == 409
    )
    assert client.get(path, headers=auth["other"][1]).status_code == 404
    assert (
        client.post(progress, headers=internal, json=actor).json()["customer_answers"]
        == body["answers"]
    )
    with sf.begin() as db:
        events = db.scalars(
            select(WorkOrderEvent).where(WorkOrderEvent.event == "followup_answer")
        ).all()
        assert len(events) == 1 and events[0].wo_id == original["work_order_id"]
        assert json.loads(events[0].ref)["customer_user_id"] == owner_id
        user = db.get(User, owner_id)
        user.verified_email_sha256 = None
    assert client.get(path, headers=owner).status_code == 404


def test_signed_assignment_and_consent_still_apply(business):
    client, sid, auth, sf, _ = business
    path = f"{ROOT}/{sid}/followup"
    with sf.begin() as db:
        lead = db.get(LandingContactSubmission, sid)
        lead.source = "cs_intake"
        lead.meta_json = json.dumps(
            {"privacy_agreed": True, "solution_origin": True, "market_user_id": auth["other"][0]}
        )
    assert client.get(path, headers=auth["owner"][1]).status_code == 404
    assert client.get(path, headers=auth["other"][1]).status_code == 404
    with sf.begin() as db:
        lead = db.get(LandingContactSubmission, sid)
        lead.meta_json = json.dumps({"privacy_agreed": False, "solution_origin": True})
    assert client.get(path, headers=auth["owner"][1]).status_code == 404


def test_late_customer_cannot_change_reviewed_brief(business):
    client, sid, auth, _, receive = business
    receive()
    path = f"{ROOT}/{sid}/followup"
    assert client.get(path, headers=auth["owner"][1]).json()["status"] == "closed"
    assert (
        client.post(
            path, headers=auth["owner"][1], json={"answers": {"sample": "资料"}}
        ).status_code
        == 409
    )


def test_ambiguous_verified_mailbox_cannot_claim_an_unsigned_receipt(business):
    client, sid, auth, sf, _ = business
    with sf.begin() as db:
        owner = db.get(User, auth["owner"][0])
        db.get(User, auth["other"][0]).verified_email_sha256 = owner.verified_email_sha256
    assert client.get(f"{ROOT}/{sid}/followup", headers=auth["owner"][1]).status_code == 404
