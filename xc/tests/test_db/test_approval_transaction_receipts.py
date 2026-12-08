import json
from contextlib import contextmanager
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from sqlalchemy import event, text
from sqlalchemy.orm import Session
from starlette.requests import Request

from app.application import approval_workspace_app_service as approval
from app.db.models import User
from app.db.models.approval import ApprovalFlow, ApprovalFlowNode, ApprovalRecord, ApprovalRequest
from app.domain.context.current_request import owned_tenant_scope
from app.domain.shared_services.ai_action_audit_service import ensure_ai_action_audit_table


@pytest.fixture
def database(isolated_business_engine, monkeypatch):
    engine = isolated_business_engine
    tables = (User, ApprovalFlow, ApprovalFlowNode, ApprovalRequest, ApprovalRecord)
    for table in tables:
        table.__table__.create(engine)
    ensure_ai_action_audit_table(engine)
    with Session(engine) as session:
        session.add(
            User(id=7, tenant_id=12, username="reviewer", password="fixture", is_active=True)
        )
        session.add(
            ApprovalFlow(
                id=1,
                flow_key="flow",
                flow_name="Review",
                allow_transfer=False,
                allow_delegate=False,
            )
        )
        session.add(
            ApprovalFlowNode(
                id=1,
                flow_id=1,
                node_order=1,
                node_name="Review",
                approver_type="user",
                approver_ids="[7]",
            )
        )
        session.commit()

    @contextmanager
    def transaction():
        with Session(engine, expire_on_commit=True) as session:
            yield session
            session.commit()

    monkeypatch.setattr(approval, "get_db", transaction)
    monkeypatch.setattr(approval, "_resolve_actor", lambda *a: 7)
    monkeypatch.setattr(approval, "notify_mobile_user", Mock())
    with owned_tenant_scope(12):
        yield engine


def submission_audit_count(session):
    return session.scalar(text("SELECT count(*) FROM ai_action_audit WHERE action='approval.submit'"))


def request(key=""):
    headers = [(b"idempotency-key", key.encode())] if key else []
    return Request({"type": "http", "headers": headers})


def test_submit_produces_frozen_receipt_and_replays_only_original_identity(database):
    body = {"flow_key": "flow", "title": "same title", "business_id": 1}
    first = approval.submit_request(request("op1"), body)
    repeated = approval.submit_request(request("op1"), body)
    assert first["success"] and repeated["replayed"] and repeated["data"] == first["data"]
    with pytest.raises(HTTPException) as changed:
        approval.submit_request(request("op1"), {**body, "title": "another"})
    assert changed.value.status_code == 409
    assert approval.submit_request(request("op2"), body)["data"]["id"] != first["data"]["id"]
    with Session(database) as session:
        assert session.query(ApprovalRequest).count() == 2
        assert submission_audit_count(session) == 2


def test_rejection_retry_finishes_original_cleanup_without_a_second_vote(database, monkeypatch):
    body = {"flow_key": "flow", "title": "review", "business_type": "workflow_tool"}
    first = approval.submit_request(request(), body)
    number = first["data"]["request_no"]
    cleanup = Mock(
        side_effect=[
            {"code": "approval_cleanup_pending", "agent_run_id": "original"},
            {"code": "approval_rejected", "agent_run_id": "original"},
        ]
    )
    monkeypatch.setattr(approval, "_drop_pending_ai_workflow_after_rejection", cleanup)
    monkeypatch.setattr(approval, "_project_workflow", Mock())
    reason = {"reason": "declined"}
    decision = approval.reject_request(first["data"]["id"], request(), reason)
    assert decision["success"] and decision["data"]["workflow_cleanup"] == "requires_reconciliation"
    retried = approval.reject_request(first["data"]["id"], request(), reason)
    assert (
        retried["success"] and retried["data"]["workflow_execution"]["code"] == "approval_rejected"
    )
    assert [call.kwargs for call in cleanup.call_args_list] == [
        {"request_no": number, "reason": "declined"}
    ] * 2
    with Session(database) as session:
        assert session.query(ApprovalRecord).count() == 1
        assert session.query(ApprovalRequest).one().status == "rejected"
    assert approval.notify_mobile_user.call_count == 1
    assert (
        approval.reject_request(first["data"]["id"], request(), {"reason": "changed"}).status_code
        == 403
    )


def test_submit_and_reject_have_no_postcommit_orm_read(database, monkeypatch):
    # Hold the fault armed from the commit through receipt/notification delivery.
    state = {"armed": False}

    def arm(_connection):
        state["armed"] = True

    def forbid(_connection, _cursor, statement, *_):
        if state["armed"] and statement.lstrip().upper().startswith("SELECT"):
            raise OSError("postcommit read unavailable")

    event.listen(database, "commit", arm)
    event.listen(database, "before_cursor_execute", forbid)
    try:
        result = approval.submit_request(request(), {"flow_key": "flow", "title": "receipt"})
        assert result["success"] and state["armed"]
        state["armed"] = False
        result = approval.reject_request(result["data"]["id"], request(), {"reason": "declined"})
        assert result["success"] and state["armed"]
    finally:
        event.remove(database, "commit", arm)
        event.remove(database, "before_cursor_execute", forbid)
    with Session(database) as reader:
        assert reader.query(ApprovalRequest).one().status == "rejected"
        assert reader.query(ApprovalRecord).count() == 1


def test_concurrent_keyed_submissions_share_one_request_and_voting_timeline(database):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    ready = Barrier(2)

    def submit():
        with owned_tenant_scope(12):
            ready.wait(timeout=5)
            return approval.submit_request(
                request("same-operation"), {"flow_key": "flow", "title": "race"}
            )

    with ThreadPoolExecutor(2) as workers:
        futures = [workers.submit(submit) for _ in range(2)]
        responses = [future.result(timeout=10) for future in futures]
    assert all(response["success"] for response in responses)
    assert len({response["data"]["id"] for response in responses}) == 1
    with Session(database) as reader:
        assert reader.query(ApprovalRequest).count() == 1
        assert submission_audit_count(reader) == 1


def test_failed_precommit_submit_leaves_no_approval_or_notification(database, monkeypatch):
    from app.application.approval_workspace import request_lifecycle

    notify = Mock()
    monkeypatch.setattr(request_lifecycle, "notify_committed_approval", notify)

    def fail(*_):
        raise OSError("temporary commit failure")

    event.listen(Session, "before_commit", fail)
    try:
        stopped = approval.submit_request(request("op"), {"flow_key": "flow", "title": "receipt"})
    finally:
        event.remove(Session, "before_commit", fail)
    assert stopped.status_code == 503 and json.loads(stopped.body)["reconciliation_required"]
    with Session(database) as reader:
        assert reader.query(ApprovalRequest).count() == 0
        assert submission_audit_count(reader) == 0
    notify.assert_not_called()


def test_lost_commit_reply_reuses_the_original_key(database):
    def fail(*_):
        raise OSError("lost acknowledgement")

    event.listen(Session, "after_commit", fail)
    body = {"flow_key": "flow", "title": "receipt"}
    try:
        stopped = approval.submit_request(request("original"), body)
    finally:
        event.remove(Session, "after_commit", fail)
    assert stopped.status_code == 503 and json.loads(stopped.body)["retryable"] is False
    result = approval.submit_request(request("original"), body)
    assert result["success"] and result["replayed"]
    assert result["data"]["request_no"] == json.loads(stopped.body)["request_no"]
    with Session(database) as reader:
        assert reader.query(ApprovalRequest).count() == 1
        assert submission_audit_count(reader) == 1


def test_original_applicant_recovers_one_consumed_creation_event(database, monkeypatch):
    import asyncio

    from app import db
    from app.db.models.neuro_event_log import NeuroEventLog
    from app.mod_sdk import neuro_bus_runtime
    from app.neuro_bus import application_neuro_bridge, bus
    from app.neuro_bus.domains.application_event_consumers import handle_application_observation

    events = []
    transport = Mock(is_running=False)
    transport.publish.side_effect = lambda event, **_: events.append(event) or True
    monkeypatch.setattr(bus, "get_neuro_bus", lambda: transport)
    monkeypatch.setattr(application_neuro_bridge, "_stack_on", lambda: True)
    monkeypatch.setattr(neuro_bus_runtime, "is_neuro_bus_runtime_via_mod_enabled", lambda: False)
    monkeypatch.setattr(db, "SessionLocal", lambda: Session(database))
    payload = {"flow_key": "flow", "title": "event recovery"}
    original = request("retry-once")
    first = approval.submit_request(original, payload)
    assert first["event_delivery"]["status"] == "unconfirmed"
    transport.is_running = True
    assert approval.submit_request(original, payload)["replayed"] and not events
    recovery = request("retry-once")
    recovery.scope["headers"].append((b"x-reconcile-approval-event", b"1"))
    result = approval.submit_request(recovery, payload)
    assert result["data"]["id"] == first["data"]["id"]
    assert result["event_delivery"]["status"] == "queued"
    assert len(events) == 1
    # Two recoveries can race the original observer; the consumer commits one original event.
    again = approval.submit_request(recovery, payload)
    assert again["event_delivery"]["event_id"] == result["event_delivery"]["event_id"]
    assert len(events) == 2
    for observed in events:
        assert observed.metadata.event_id == result["event_delivery"]["event_id"]
        asyncio.run(handle_application_observation(observed))
    confirmed = approval.submit_request(recovery, payload)
    assert confirmed["event_delivery"]["status"] == "consumed"
    assert len(events) == 2
    with Session(database) as reader:
        assert reader.query(NeuroEventLog).count() == 1
        assert reader.query(ApprovalRequest).count() == 1
        assert submission_audit_count(reader) == 1
