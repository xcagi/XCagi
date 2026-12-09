"""Exercise the installed OA package with real sessions, approval rows and audit records."""

import json
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.application import approval_workspace_app_service
from app.db.models.approval import ApprovalFlow, ApprovalFlowNode, ApprovalRecord, ApprovalRequest
from app.db.models.tenant import Tenant
from app.db.models.user import Session as LoginSession
from app.db.models.user import User
from app.domain.context.current_request import tenant_scope
from app.domain.shared_services.ai_action_audit_service import ensure_ai_action_audit_table
from app.fastapi_routes.approval import router as approval_router
from app.infrastructure.mods.install_receipts import mark_runtime_loaded
from app.middleware.csrf import CSRFMiddleware
from app.middleware.industry_context import IndustryContextMiddleware
from app.mod_sdk.mods_bus import import_mod_backend_py
from app.utils.time import utc_now_naive
from tests.test_approval_bridge_mod import _load_approval_bridge_blueprints

MOD = "xcagi-oa"
BASE = f"/api/mod/{MOD}"
REQUESTS = f"{BASE}/requests"
HOST = "/api/approval"
BRIDGE = "/api/mod/xcagi-approval-bridge"
FIELDS = {
    "oa_leave": {"leave_type": "年假", "start_date": "2026-12-10", "end_date": "2026-12-11"},
    "oa_travel": {"destination": "上海", "start_date": "2026-12-10", "end_date": "2026-12-10"},
    "oa_expense": {"expense_date": "2026-12-10", "amount": "245.60", "category": "交通"},
    "oa_seal": {"document_name": "展会参展协议", "seal_type": "公章", "copies": 2},
}


def application(kind="oa_leave", **changes):
    return {
        "flow_key": f"oa:1:review-{kind}",
        "business_type": kind,
        "title": "展会安排",
        "description": "展会期间需要办理本项工作",
        "idempotency_key": f"sample-{kind}",
        "business_data": FIELDS[kind],
    } | changes


def sign_in(client, uid):
    client.cookies.set("session_id", f"mod-session-{uid}")


@pytest.fixture
def office(mod_accounts, signed_runtime_mod, monkeypatch):
    source = Path(__file__).resolve().parents[2] / "mods" / "system" / MOD
    assert (source / "manifest.json").is_file()
    installed = signed_runtime_mod.install(mod_id=MOD, source=source, owner="")
    mark_runtime_loaded(MOD, mods_root=str(signed_runtime_mod.root), api_registered=True)
    entry = import_mod_backend_py(str(installed), MOD, "blueprints")
    ensure_ai_action_audit_table(mod_accounts.engine)
    monkeypatch.setattr(approval_workspace_app_service, "notify_mobile_user", lambda *args: None)
    with mod_accounts.sessions.begin() as db:
        for uid in (5, 6, 7):
            db.add(
                User(
                    id=uid,
                    username=f"colleague-{uid}",
                    password="fixture",
                    tenant_id=1,
                    market_user_id=100 + uid,
                    tier="enterprise",
                    role="user",
                )
            )
            db.add(
                LoginSession(
                    session_id=f"mod-session-{uid}",
                    user_id=uid,
                    tenant_id=1,
                    market_user_id=100 + uid,
                    account_kind="enterprise",
                    market_is_enterprise=True,
                    expires_at=utc_now_naive() + timedelta(hours=1),
                )
            )
        db.flush()
        db.get(Tenant, 1).owner_user_id = 7
        db.get(Tenant, 2).owner_user_id = 2
        for uid in (1, 2, 5, 6, 7):
            row = db.query(LoginSession).filter_by(user_id=uid).one()
            row.entitled_mod_ids_json = json.dumps([MOD])
        for kind in FIELDS:
            flow = ApprovalFlow(
                flow_key=f"oa:1:review-{kind}",
                flow_name=f"审批 {kind}",
                business_type=kind,
                created_by=7,
                allow_transfer=False,
                allow_delegate=False,
                allow_withdraw=True,
            )
            flow.nodes = [
                ApprovalFlowNode(
                    node_name="主管核准",
                    node_order=1,
                    approver_type="user",
                    approver_ids="[5]",
                )
            ]
            db.add(flow)
    app = FastAPI()
    app.add_middleware(CSRFMiddleware)
    app.add_middleware(IndustryContextMiddleware)
    app.include_router(approval_router)
    _load_approval_bridge_blueprints().register_fastapi_routes(app, "xcagi-approval-bridge")
    entry.register_fastapi_routes(app, MOD)
    # Let actual login and industry middleware set the request tenant.
    with tenant_scope(None), TestClient(app) as client:
        client.get(f"{BASE}/flows", params={"business_type": "oa_leave"})
        client.headers["X-CSRF-Token"] = client.cookies["csrf_token"]
        sign_in(client, 1)
        yield client


@pytest.mark.parametrize(
    ("kind", "action", "expected"),
    [
        ("oa_leave", "approve", "approved"),
        ("oa_travel", "reject", "rejected"),
        ("oa_expense", "withdraw", "withdrawn"),
        ("oa_seal", "approve", "approved"),
    ],
)
def test_office_form_through_final_receipt(office, mod_accounts, kind, action, expected):
    flows = office.get(f"{BASE}/flows", params={"business_type": kind})
    assert flows.status_code == 200, flows.text
    assert [row["flow_key"] for row in flows.json()["data"]] == [f"oa:1:review-{kind}"]
    form = application(kind)
    first = office.post(REQUESTS, json=form)
    assert first.status_code == 200, first.text
    pending = first.json()["data"]
    assert (pending["business_type"], pending["status"], pending["applicant_id"]) == (
        kind,
        "pending",
        1,
    )
    assert pending["request_no"]
    path = f"{REQUESTS}/{pending['id']}"
    replay = office.post(REQUESTS, json=form)
    assert replay.status_code == 200, replay.text
    assert replay.json()["data"]["request_no"] == pending["request_no"]
    changed = office.post(REQUESTS, json=form | {"description": "另一笔申请"})
    assert changed.status_code == 409, changed.text
    assert [
        r["id"] for r in office.get(REQUESTS, params={"queue": "initiated"}).json()["data"]
    ] == [pending["id"]]
    sign_in(office, 5)
    inbox = office.get(REQUESTS, params={"queue": "pending"})
    assert inbox.status_code == 200, inbox.text
    assert [r["id"] for r in inbox.json()["data"]] == [pending["id"]]
    if action == "withdraw":
        refused = office.post(path + "/withdraw", json={})
        assert refused.status_code in (403, 404), refused.text
        sign_in(office, 1)
    decision = office.post(
        f"{path}/{action}", json={"reason": "材料不足"} if action == "reject" else {}
    )
    assert decision.status_code == 200, decision.text
    sign_in(office, 1)
    detail = office.get(path)
    assert detail.status_code == 200, detail.text
    final = detail.json()["data"]
    assert final["status"] == expected and final["request_no"] == pending["request_no"]
    assert final["records"][-1]["action"] == action
    with tenant_scope(1), mod_accounts.sessions() as db:
        row = db.query(ApprovalRequest).one()
        assert (row.tenant_id, row.applicant_id, row.status) == (1, 1, expected)
        assert row.request_no == pending["request_no"]
        record = db.query(ApprovalRecord).one()
        assert (record.action, record.approver_id) == (action, 1 if action == "withdraw" else 5)
        actions = list(
            db.scalars(text("SELECT action FROM ai_action_audit WHERE action LIKE 'approval.%'"))
        )
        assert actions.count("approval.submit") == actions.count(f"approval.{action}") == 1


@pytest.mark.parametrize(
    ("kind", "changed"),
    [
        ("oa_leave", {"end_date": "2026-12-09"}),
        ("oa_travel", {"destination": "  "}),
        ("oa_expense", {"amount": "100.001"}),
        ("oa_expense", {"amount": "0.00"}),
        ("oa_seal", {"copies": 0}),
        ("oa_seal", {"copies": True}),
    ],
)
def test_invalid_office_fields_leave_no_business_record(office, mod_accounts, kind, changed):
    form = application(kind, business_data=FIELDS[kind] | changed)
    response = office.post(REQUESTS, json=form)
    assert response.status_code in (400, 422), response.text
    with tenant_scope(1), mod_accounts.sessions() as db:
        assert db.query(ApprovalRequest).count() == 0


def test_unrelated_employees_cannot_read_or_act_for_participants(office):
    create = office.post(REQUESTS, json=application())
    assert create.status_code == 200, create.text
    rid = create.json()["data"]["id"]
    # UID 6 belongs to the same enterprise and UID 2 to a different enterprise.
    for uid in (6, 2):
        sign_in(office, uid)
        office.headers["X-User-ID"] = "5"
        for queue in ("initiated", "pending"):
            reply = office.get(REQUESTS, params={"queue": queue})
            assert reply.status_code == 200, reply.text
            assert reply.json()["data"] == []
        for prefix in (HOST, BRIDGE):
            listed = office.get(f"{prefix}/requests", params={"business_type": "oa_leave"})
            assert listed.status_code == 200, listed.text
            assert listed.json()["data"] == []
        for prefix in (BASE, HOST, BRIDGE):
            detail = office.get(f"{prefix}/requests/{rid}")
            assert detail.status_code in (403, 404), detail.text
        denied = office.post(f"{REQUESTS}/{rid}/approve", json={})
        assert denied.status_code in (403, 404), denied.text
    sign_in(office, 1)
    assert office.get(f"{REQUESTS}/{rid}").json()["data"]["status"] == "pending"


def test_session_and_package_entitlement_are_checked(office, mod_accounts):
    office.cookies.delete("session_id")
    assert office.post(REQUESTS, json=application()).status_code == 401
    sign_in(office, 1)
    with mod_accounts.sessions.begin() as db:
        db.query(LoginSession).filter_by(user_id=1).one().entitled_mod_ids_json = "[]"
    assert office.post(REQUESTS, json=application()).status_code == 403
    for prefix in (HOST, BRIDGE):
        assert office.post(f"{prefix}/requests", json=application()).status_code == 403
    with tenant_scope(1), mod_accounts.sessions() as db:
        assert db.query(ApprovalRequest).count() == 0


def test_unmatched_flow_and_unavailable_reviewers_are_rejected(office, mod_accounts):
    mismatch = office.post(
        REQUESTS, json=application("oa_expense", flow_key="oa:1:review-oa_leave")
    )
    assert 400 <= mismatch.status_code < 500, mismatch.text
    with mod_accounts.sessions.begin() as db:
        flow = db.query(ApprovalFlow).filter_by(flow_key="oa:1:review-oa_leave").one()
        flow.nodes[0].approver_ids = "[2]"
    no_flow = office.get(f"{BASE}/flows", params={"business_type": "oa_leave"})
    assert no_flow.status_code == 200 and no_flow.json()["data"] == [], no_flow.text
    response = office.post(REQUESTS, json=application())
    assert 400 <= response.status_code < 500, response.text
    with tenant_scope(1), mod_accounts.sessions() as db:
        assert db.query(ApprovalRequest).count() == 0


def test_admin_configures_a_usable_flow_from_current_enterprise(office):
    template = {"business_type": "oa_travel", "flow_name": "客户拜访", "reviewer_id": 5}
    assert office.get(f"{BASE}/reviewers").status_code == 403
    assert office.post(f"{BASE}/flows", json=template).status_code == 403
    sign_in(office, 7)
    reviewers = office.get(f"{BASE}/reviewers")
    assert reviewers.status_code == 200, reviewers.text
    assert {row["id"] for row in reviewers.json()["data"]} == {1, 5, 6, 7}
    assert office.post(f"{BASE}/flows", json=template | {"reviewer_id": 2}).status_code == 422
    created = office.post(f"{BASE}/flows", json=template)
    assert created.status_code == 200, created.text
    flow = created.json()["data"]
    duplicate_flow = office.post(f"{BASE}/flows", json=template)
    assert duplicate_flow.status_code == 200, duplicate_flow.text
    assert duplicate_flow.json()["data"]["id"] == flow["id"]
    key = flow["flow_key"]
    sign_in(office, 1)
    submitted = office.post(REQUESTS, json=application("oa_travel", flow_key=key))
    assert submitted.status_code == 200, submitted.text
    sign_in(office, 5)
    inbox = office.get(REQUESTS, params={"queue": "pending"})
    receipt = submitted.json()["data"]
    assert [row["request_no"] for row in inbox.json()["data"]] == [receipt["request_no"]]
    sign_in(office, 2)
    foreign = office.patch(f"{BASE}/flows/{flow['id']}/active", json={"is_active": False})
    assert foreign.status_code == 404, foreign.text
    sign_in(office, 7)
    deactivated = office.patch(f"{BASE}/flows/{flow['id']}/active", json={"is_active": False})
    assert deactivated.status_code == 200, deactivated.text
    sign_in(office, 1)
    offered = office.get(f"{BASE}/flows", params={"business_type": "oa_travel"}).json()["data"]
    assert key not in {row["flow_key"] for row in offered}
    duplicate = office.post(REQUESTS, json=application("oa_travel", flow_key=key))
    assert duplicate.status_code == 200 and duplicate.json()["data"]["id"] == receipt["id"]
    new = office.post(REQUESTS, json=application("oa_travel", flow_key=key, idempotency_key="new"))
    assert new.status_code in (404, 409), new.text
    sign_in(office, 5)
    resolved = office.post(f"{REQUESTS}/{receipt['id']}/approve", json={})
    assert resolved.status_code == 200 and resolved.json()["data"]["status"] == "approved"


def test_generic_mobile_worklist_retains_general_approvals_only(office, mod_accounts):
    from app.fastapi_routes.mobile_extensions.read_models import (
        MobileReadModels,
        MobileReadModelsPorts,
    )

    created = office.post(REQUESTS, json=application())
    assert created.status_code == 200, created.text
    with tenant_scope(1), mod_accounts.sessions.begin() as db:
        ordinary = ApprovalFlow(flow_key="ordinary", flow_name="通用", business_type="general")
        db.add(ordinary)
        db.flush()
        db.add(
            ApprovalRequest(
                request_no="ordinary-receipt",
                tenant_id=1,
                flow_id=ordinary.id,
                applicant_id=1,
                business_type="general",
                title="通用申请",
                status="pending",
            )
        )
    reader = MobileReadModels(MobileReadModelsPorts(database=mod_accounts.sessions))
    assert [row["request_no"] for row in reader.approval_rows((1, 1))] == ["ordinary-receipt"]
