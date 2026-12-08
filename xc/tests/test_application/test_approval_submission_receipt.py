"""Verify the public approval creation result against a fresh business and audit read."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, text

from app.application import approval_workspace_app_service as svc
from app.application.approval_workspace import request_lifecycle
from app.db.models.approval import ApprovalFlow, ApprovalFlowNode, ApprovalRecord, ApprovalRequest
from app.db.models.user import User
from app.db.session import _unit_of_work
from app.domain.shared_services.ai_action_audit_service import ensure_ai_action_audit_table
from app.fastapi_routes.approval import router
from tests.fixtures.task_admission import admission_sessions as admission_sessions
from tests.test_approval_bridge_mod import _load_approval_bridge_blueprints

HOST = "/api/approval/requests"
MOD = "/api/mod/xcagi-approval-bridge/requests"
FORM = {"flow_key": "purchases", "business_id": 42, "title": "Approve supplies"}


@pytest.fixture
def submission(admission_sessions, monkeypatch):
    factory = admission_sessions
    with factory() as db:
        engine = db.get_bind()
        for model in (User, ApprovalFlow, ApprovalFlowNode, ApprovalRequest, ApprovalRecord):
            model.__table__.create(engine)
        ensure_ai_action_audit_table(engine)
        db.add(User(id=7, tenant_id=1, username="applicant", password="test", is_active=True))
        db.add(
            ApprovalFlow(
                id=1,
                flow_key="purchases",
                flow_name="Purchases",
                allow_transfer=False,
                allow_delegate=False,
            )
        )
        db.flush()
        db.add(ApprovalFlowNode(flow_id=1, node_name="Review", node_order=1, approver_type="user"))
        db.commit()

    # Use the host unit of work, with the session identity provider isolated.
    monkeypatch.setattr(svc, "get_db", lambda: contextmanager(_unit_of_work)(factory, label="test"))
    monkeypatch.setattr(svc, "_resolve_actor", lambda *args: 7)
    app = FastAPI()
    app.dependency_overrides[svc.get_logged_in_user] = lambda: 7
    app.include_router(router)
    _load_approval_bridge_blueprints().register_fastapi_routes(app, "xcagi-approval-bridge")
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, factory, engine


def counts(factory):
    with factory() as db:
        return (
            db.query(ApprovalRequest).count(),
            db.scalar(text("SELECT count(*) FROM ai_action_audit WHERE action='approval.submit'")),
        )


def test_original_approval_survives_lost_commit_ack_and_mod_replay(submission, monkeypatch):
    client, factory, _ = submission
    observed = []
    monkeypatch.setattr(
        request_lifecycle,
        "notify_committed_approval",
        lambda row, **kwargs: observed.append((row.request_no, counts(factory))),
    )

    def lose_ack(db):
        raise OSError("commit acknowledged by database, lost by application")

    event.listen(factory, "after_commit", lose_ack, once=True)
    form = {**FORM, "idempotency_key": "operation-one", "business_data": {"a": 1, "b": 2}}
    receipt = client.post(HOST, json=form)
    assert receipt.status_code == 200, receipt.text
    original = receipt.json()["data"]
    replay = client.post(MOD, json={**form, "business_data": {"b": 2, "a": 1}})
    assert replay.status_code == 200, replay.text
    assert replay.json()["deduplicated"] and replay.json()["data"] == original
    assert observed == [(original["request_no"], (1, 1))]
    assert client.post(MOD, json={**form, "title": "Changed scope"}).status_code == 409
    assert client.post(HOST, json=form, headers={"Idempotency-Key": "mismatch"}).status_code == 400
    assert counts(factory) == (1, 1)
    assert client.post(HOST, json={**form, "idempotency_key": "operation-two"}).status_code == 200
    assert counts(factory) == (2, 2)


def test_audit_fault_and_revoked_applicant_leave_no_request(submission):
    client, factory, engine = submission

    def fail_audit(conn, cursor, statement, parameters, context, executemany):
        if "INSERT INTO ai_action_audit" in statement:
            raise OSError("audit unavailable")

    event.listen(engine, "before_cursor_execute", fail_audit)
    try:
        assert client.post(MOD, json=FORM).status_code == 500
    finally:
        event.remove(engine, "before_cursor_execute", fail_audit)
    assert counts(factory) == (0, 0)
    with factory.begin() as db:
        db.get(User, 7).is_active = False
    assert client.post(HOST, json=FORM, headers={"X-User-ID": "17"}).status_code == 403
    assert counts(factory) == (0, 0)


def test_concurrent_host_and_mod_submit_once(submission):
    client, factory, _ = submission
    barrier = Barrier(2)

    def submit(path):
        barrier.wait(timeout=10)
        if path == HOST:
            return client.post(path, json=FORM, headers={"Idempotency-Key": "concurrent"})
        return client.post(path, json={**FORM, "idempotency_key": "concurrent"})

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, (HOST, MOD)))
    assert [r.status_code for r in results] == [200, 200], [r.text for r in results]
    assert len({r.json()["data"]["id"] for r in results}) == 1
    assert counts(factory) == (1, 1)


def test_unknown_ack_preserves_original_number_until_scoped_readback(submission, monkeypatch):
    client, factory, _ = submission

    def lose_ack(db):
        raise OSError("commit reply lost")

    with monkeypatch.context() as fault:

        def offline(self, *args):
            raise OSError("readback unavailable")

        fault.setattr(request_lifecycle.RequestLifecycle, "_submitted_receipt", offline)
        event.listen(factory, "after_commit", lose_ack, once=True)
        result = client.post(HOST, json=FORM)
    assert result.status_code == 503, result.text
    uncertain = result.json()
    assert uncertain["retryable"] is False and uncertain["reconciliation_required"] is True
    with factory() as db:
        row = db.query(ApprovalRequest).one()
        assert (row.request_no, row.applicant_id, row.tenant_id) == (uncertain["request_no"], 7, 1)
    assert counts(factory) == (1, 1)


@pytest.mark.parametrize("cleanup", [False, True], ids=["delete", "bulk_cleanup"])
def test_retired_submission_cannot_reopen_approval(submission, cleanup):
    client, factory, _ = submission
    form = {**FORM, "idempotency_key": "retired"}
    submitted = client.post(HOST, json=form)
    assert submitted.status_code == 200, submitted.text
    request_id = submitted.json()["data"]["id"]
    withdrawn = client.post(f"{HOST}/{request_id}/withdraw", json={})
    assert withdrawn.status_code == 200, withdrawn.text
    if cleanup:
        deleted = client.post(f"{HOST}/cleanup", json={"statuses": ["withdrawn"]})
    else:
        deleted = client.delete(f"{HOST}/{request_id}")
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["data"]["deleted"] == 1
    assert counts(factory) == (0, 1)

    for title in (form["title"], "Changed intent"):
        replay = client.post(MOD, json={**form, "title": title})
        assert replay.status_code == 410, replay.text
    assert counts(factory) == (0, 1)
    new_intent = client.post(MOD, json={**form, "idempotency_key": "fresh"})
    assert new_intent.status_code == 200, new_intent.text
    assert counts(factory) == (1, 2)
