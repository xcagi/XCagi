"""Actual market authentication, SQL and HTTP readback, no delivery hooks."""
import hashlib
import json
from uuid import uuid4
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from modstore_server import customer_service_api as api
from modstore_server import customer_delivery_failure, customer_service_delivery_payment_api
from modstore_server.models import Base, User
from modstore_server.models_cs import (
    CustomerServiceTicket, CustomerServiceSession, CustomerServiceAuditLog, CustomerServiceAction,
)
from modstore_server.auth_service import create_access_token
import pytest


def test_bound_product_issue_is_read_only(tmp_path, monkeypatch):
    from modstore_server.db import db_base
    from modstore_server import models, auth_service
    from modstore_server.infrastructure import db as infra_db
    engine = create_engine(f"sqlite:///{tmp_path/'review.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine)
    for mod in (db_base, models):
        monkeypatch.setattr(mod, "get_session_factory", lambda: factory)
        monkeypatch.setattr(mod, "_engine", engine)
        monkeypatch.setattr(mod, "_SessionFactory", factory)
    monkeypatch.setattr(auth_service, "get_session_factory", lambda: factory)
    monkeypatch.setattr(infra_db, "get_session_factory", lambda: factory)
    with factory.begin() as db:
        db.add_all([User(id=i, username=f"virtual{i}", password_hash="unused", is_admin=(i==1)) for i in (1, 2, 3)])
        db.add_all([CustomerServiceSession(id=i, user_id=i) for i in (2,3)])
        for id, sid, uid, intent in [(11,2,2,"product_issue"), (12,2,2,"custom_delivery"),
                                       (13,3,3,"product_issue"), (14,3,2,"product_issue")]:
            db.add(CustomerServiceTicket(id=id, user_id=uid, session_id=sid,
                                         ticket_no=f"virtual-{id}", intent=intent, status="processing"))
        db.add(CustomerServiceAuditLog(ticket_id=11, actor_user_id=2, event_type="ticket_supplemented", actor_type="user"))
    def forbidden(*args, **kwargs):
        pytest.fail("delivery reconciliation or dispatch invoked")
    monkeypatch.setattr(customer_delivery_failure, "reconcile_runtime_failures", forbidden)
    monkeypatch.setattr(customer_service_delivery_payment_api, "reconcile_custom_delivery_payment", forbidden)
    monkeypatch.setattr(api, "_schedule_customer_ticket_incident", forbidden)
    readonly = True
    @event.listens_for(engine, "before_cursor_execute")
    def sql_guard(conn,cursor,statement,parameters,context,executemany):
        if readonly:
            assert statement.lstrip().upper().startswith(("SELECT","PRAGMA")), statement
    app=FastAPI()
    app.include_router(api.router)
    client=TestClient(app)
    def auth(i):
        return {"Authorization":"Bearer "+create_access_token(i,f"virtual{i}",is_admin=(i==1))}
    def get(id, user, no, actor=1, transcript=False):
        return client.get(f"/api/customer-service/tickets/{id}/product-issue-review",
                          headers=auth(actor),params=dict(market_user_id=user,ticket_no=no,include_transcript=transcript))
    for transcript in (False,True):
        valid=get(11,2,"virtual-11",transcript=transcript)
        assert valid.status_code==200,valid.text
        assert valid.json()["ticket"]["id"]==11
        if not transcript:
            assert valid.json()["audit_logs"][0]["event_type"]=="ticket_supplemented"
        for id, uid,no in [(12,2,"virtual-12"),(13,2,"virtual-13"),(11,2,"wrong"),(14,2,"virtual-14"),(999,2,"virtual-999")]:
            assert get(id,uid,no,transcript=transcript).status_code==404
        assert get(11,2,"virtual-11",actor=2,transcript=transcript).status_code==403


    fields = ("id", "ticket_no", "user_id", "session_id", "intent", "status", "updated_at", "evidence")
    ticket = get(11,2,"virtual-11").json()["ticket"]
    snapshot = hashlib.sha256(json.dumps([ticket[k] for k in fields], sort_keys=True,
                                         ensure_ascii=False,separators=(",",":")).encode()).hexdigest()
    request = {"note":"合成工单人工回告，仅作接口验收", "request_id":str(uuid4()),
               "expected_support_snapshot":snapshot}
    readonly = False  # Writes only through the actual explicit reply endpoint.
    endpoint = "/api/customer-service/tickets/11/reply"
    assert client.post(endpoint,json=request,headers=auth(2)).status_code==403
    assert client.post("/api/customer-service/tickets/13/reply",json=request,headers=auth(1)).status_code==409
    assert client.post(endpoint,json=request,headers=auth(1)).status_code==200
    assert client.post(endpoint,json=request,headers=auth(1)).json()["replayed"]
    # Contrived foreign rows must not become evidence solely by role/action strings.
    with factory.begin() as db:
        for target, note in [("2","缺少原会话和审计"),("3","跨会话的无效动作")]:
            db.add(CustomerServiceAction(ticket_id=11,user_id=1,action_type="ticket.reply",
                target_type="session",target_id=target,status="completed",
                request_json=json.dumps({"note":note}),result_json=json.dumps({"session_id":int(target)}),
                idempotency_key="admin-ticket-reply:11:"+str(uuid4())))
    readonly=True
    result=get(11,2,"virtual-11").json()
    assert len(result["actions"])==1
    assert result["actions"][0]["request"]=={"note":request["note"]}
    transcript=get(11,2,"virtual-11",transcript=True).json()
    assert len([m for m in transcript["messages"] if m["content"]==request["note"]])==1
    assert get(13,3,"virtual-13").json()["actions"]==[]
