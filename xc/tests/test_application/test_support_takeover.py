import asyncio
import json
from uuid import uuid4

import pytest

from app.application import (
    support_employee_origin as origin,
    user_cs_im_bridge as bridge,
)
from app.fastapi_routes import desktop_automation as routes
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.fixtures.xiaox_http_runtime import runtime_entry as runtime_entry


@pytest.fixture
def receive(runtime_entry, tmp_path, monkeypatch):
    from app.application import desktop_consent
    from app.utils import deployment

    state = runtime_entry
    request = state.actor.request
    request.scope["client"] = ("127.0.0.1", 41234)
    context = {**state.actor.context, "_local_admin_request": True}
    scope = {
        "owner": str(context["user_id"]),
        "tenant": str(context["tenant_id"]),
        "authorization_sha256": origin._canonical(context["_actor_authorization"]),
    }
    monkeypatch.setattr(
        origin,
        "_authorized_request",
        lambda req, ctx: scope if ctx == context else None,
    )
    monkeypatch.setattr(origin, "_scope", lambda ctx: scope if ctx == context else None)
    monkeypatch.setattr(routes, "request_runtime_context", lambda _: context)
    monkeypatch.setattr(deployment, "is_desktop_mode", lambda: True)
    monkeypatch.setattr(
        desktop_consent, "reception_level", lambda _: asyncio.sleep(0, result=5)
    )
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(bridge, "is_explicit_wechat_contact", lambda _: True)
    monkeypatch.setattr(bridge, "match_wechat_target", lambda *a: True)
    event = str(uuid4())
    body = {
        "contact": "synthetic-contact",
        "message": "synthetic-private-text",
        "event": event,
    }

    def send(mode="needs_help", new_event=False, group=False, message=None, **decision):
        if new_event:
            body["event"] = str(uuid4())
            body["message"] = "synthetic-private-text-" + body["event"]
            body["contact"] = "synthetic-" + body["event"]
        body["is_group"] = group
        if message is not None:
            body["message"] = message

        async def llm(*args):
            if mode == "empty":
                return ""
            if mode == "skip":
                return json.dumps({"should_reply": False})
            if mode == "timeout":
                raise TimeoutError()
            if mode == "unknown":
                raise RuntimeError("side effect uncertain")
            return json.dumps(
                {
                    "reply_mode": mode,
                    "intent": "support",
                    "need": "delivery",
                    "should_reply": True,
                    "handoff": True,
                    "reply": "untrusted",
                    **decision,
                }
            )

        monkeypatch.setattr(bridge, "_wechat_llm_caller", lambda _: llm)
        return asyncio.run(routes.wechat_reception(body, request))

    return state, send, context


@pytest.mark.parametrize(
    "decision,topic,message",
    [
        ({"need": "order", "should_reply": False}, "order", None),
        ({"need": "none", "business_question": "order"}, "order", None),
        ({"need": "technical", "intent": "other", "handoff": False}, "technical", None),
        ({"need": "ticket", "intent": "consult"}, "ticket", None),
        ({"intent": "ticket", "need": "account", "public_topic": "account_login"}, "account", "合成订货单ZXF-723已扣费，权益页面没变化"),
        ({"intent": "support", "need": "delivery", "public_topic": "installation_error"}, "delivery", "虚构订制件PK-903交付验收失败；安装包版本错"),
        ({"intent": "support", "need": "technical", "public_topic": "general"}, "technical", "合成故障号CR-782，导出导致宿主退出，日志由客户保留"),
    ],
)
def test_private_review_due_before_dispatch(receive, monkeypatch, tmp_path, decision, topic, message):
    state, send, context = receive
    with monkeypatch.context() as patch:
        patch.setattr(origin, "take_over_support", lambda *_: asyncio.sleep(0, result="unavailable"))
        result = send("needs_help" if message else "public_guide", message=message, summary=message or "synthetic-note", **decision)
    (source,) = state.repository.list_recent()
    assert source.metadata.get("support_topic") == topic
    case = state.repository.get_task(
        user_id=source.user_id, task_id=source.metadata["task_context"]["task_id"]
    ).metadata["support_case"]
    assert case == {
        "origin": source.run_id,
        "reason": "customer_scope_required",
        "accepted": False,
        "state": "review_due",
    }
    assert result["action"] == "skip" and "reply" not in result
    assert "synthetic-" not in repr(source)
    assert result["support_help_reason"] == topic
    if message:
        assert message not in repr(source)
        assert not any(message in p.read_text() for p in tmp_path.glob("user-cs-im/*/state.json"))
    assert state.repository.get_task(
        user_id=source.user_id, task_id=source.metadata["task_context"]["task_id"], tenant_id="foreign"
    ) is None
    foreign = dict(context, tenant_id="foreign")
    assert asyncio.run(origin.take_over_support(foreign, source.run_id)) == "unavailable"
    assert send()["action"] == "skip"
    assert len(state.repository.list_recent()) == 1
    origin._review_cursor.clear()
    asyncio.run(origin.recover_support_reviews(state.actor.request, context))
    task = state.repository.get_task(user_id=source.user_id, task_id=source.metadata["task_context"]["task_id"])
    child = state.repository.get(task.active_run_id)
    assert task.attempt == 2 and child.metadata["runtime_allowed_actions"] == []
    assert child.metadata["_xiaox_input_data"]["topic"] == topic
    assert child.metadata["_xiaox_input_data"]["customer_binding"] == "unverified"
    if message:
        assert message not in repr(child)
    state.drain(child.run_id)
    assert not state.repository.get_task(user_id=source.user_id, task_id=task.task_id).metadata["support_case"]["accepted"]


def test_same_task(receive):
    state, send, context = receive
    result = send()
    assert result["support_help_state"] == "customer_scope_required", result
    rows = state.repository.list_recent()
    assert len(rows) == 2, [(r.intent, r.status) for r in rows]
    child = next(r for r in rows if r.intent == "xiaox.runtime")
    source = next(r for r in rows if r.intent == origin.INTENT)
    task = source.metadata["task_context"]["task_id"]
    assert child.metadata["task_context"]["task_id"] == task
    assert child.metadata["runtime_allowed_actions"] == []
    assert result["action"] == "skip" and "reply" not in result
    assert child.metadata["_xiaox_input_data"] == {
        "support_origin_id": source.run_id,
        "reason": "customer_scope_required",
        "customer_binding": "unverified",
        "topic": "delivery",
    }
    assert child.status == "queued"
    assert (
        state.repository.get_task(user_id=source.user_id, task_id=task).active_run_id
        == child.run_id
    )
    assert "synthetic-private-text" not in repr(
        rows
    ) and "synthetic-contact" not in repr(rows)
    assert send()["action"] == "skip"
    assert len(state.repository.list_recent()) == 2
    state.drain(child.run_id)
    assert len(state.calls) == 1
    case = state.repository.get_task(user_id=source.user_id, task_id=task).metadata[
        "support_case"
    ]
    # External-runtime double completes a turn, not a verifiable business receipt.
    assert state.repository.get(child.run_id).status == "completed"
    assert state.repository.get_task(user_id=source.user_id, task_id=task).metadata[
        "reconciliation_required"
    ]
    assert case["state"] == "reconcile" and not case["accepted"]
    assert asyncio.run(origin.take_over_support(context, source.run_id)) == "reconcile"
    assert state.queue.claim("second-worker", lease_seconds=120) is None


@pytest.mark.parametrize("mode", ["wait_customer", "refused", "timeout"])
def test_no_outbound_retry(receive, mode):
    state, send, context = receive
    reply = send(mode)
    rows = state.repository.list_recent()
    if mode == "timeout":
        assert reply["action"] == "skip" and reply["support_review"] == "queued"
        assert len(rows) == 2
    else:
        assert len(rows) == 1
        assert rows[0].metadata["support_review"] == mode
        assert asyncio.run(origin.take_over_support(context, rows[0].run_id)) == "held"


@pytest.mark.parametrize("controlled", ["", "human", "accepted", "archived", "cancel"])
def test_reopen_after_crash(receive, monkeypatch, controlled):
    from app.application import wechat_reception
    from app.application.agent_orchestrator.run_sql_repository import (
        SQLAlchemyAgentRunRepository,
    )

    state, send, context = receive
    with monkeypatch.context() as patch:
        patch.setattr(
            origin,
            "take_over_support",
            lambda *_: asyncio.sleep(0, result="unavailable"),
        )
        send()
    repo = SQLAlchemyAgentRunRepository(session_factory=state.actor.factory)
    monkeypatch.setattr(origin, "_repo", lambda: repo)
    (source,) = repo.list_recent()
    if controlled in ("human", "accepted"):
        from app.db.models.agent import AgentTaskRecord

        with state.actor.factory.begin() as db:
            task = db.query(AgentTaskRecord).one()
            metadata = json.loads(task.metadata_json)
            metadata["support_case"].update(
                state=controlled, accepted=controlled == "accepted"
            )
            task.metadata_json = json.dumps(metadata)
    if controlled == "archived":
        repo.archive_task(
            user_id=source.user_id,
            task_id=source.metadata["task_context"]["task_id"],
            archived_at=source.updated_at,
        )
    if controlled == "cancel":
        repo.request_task_control(source.run_id, "cancel", requested_by=source.user_id)
    monkeypatch.setattr(
        wechat_reception, "campus_outbox_claim", lambda _: asyncio.sleep(0, result={})
    )
    for _ in range(2):
        asyncio.run(routes.wechat_outbox_claim(state.actor.request))
    assert len(repo.list_recent()) == (1 if controlled else 2)


def test_unknown_no_replay(receive):
    state, send, context = receive
    assert send("unknown")["action"] == "skip"
    (source,) = state.repository.list_recent()
    assert source.status == "failed"
    assert asyncio.run(origin.take_over_support(context, source.run_id)) == "held"
    assert send()["action"] == "skip"
    assert state.queue.claim("worker", lease_seconds=120) is None


@pytest.mark.parametrize(
    "mode,group,expected",
    [("empty", False, 2), ("empty", True, 1), ("skip", False, 1), ("skip", True, 1)],
)
def test_silence(receive, mode, group, expected):
    state, send, context = receive
    assert send(mode, group=group)["action"] == "skip"
    rows = state.repository.list_recent()
    assert len(rows) == expected
    if expected == 2:
        source = next(r for r in rows if r.intent == origin.INTENT)
        task = state.repository.get_task(
            user_id=source.user_id, task_id=source.metadata["task_context"]["task_id"]
        )
        assert (
            task.metadata["support_case_next_action"]["action"]
            == "bind_verified_customer_ticket"
        )
        assert (
            task.metadata["support_case_next_action"]["blocked_on"]
            == "customer_binding_unverified"
        )


def test_fair_scan(receive, monkeypatch):
    state, send, context = receive
    with monkeypatch.context() as patch:
        patch.setattr(
            origin,
            "take_over_support",
            lambda *_: asyncio.sleep(0, result="unavailable"),
        )
        for _ in range(5):
            send(new_event=True)
    from app.db.models.agent import AgentTaskRecord

    with state.actor.factory.begin() as db:
        ids = [
            row.active_run_id
            for row in db.query(AgentTaskRecord).order_by(AgentTaskRecord.id).all()
        ]
    assert len(ids) == 5
    original = origin.take_over_support

    async def blocked(ctx, run_id):
        if run_id in ids[:4]:
            if run_id == ids[0]:
                raise RuntimeError("first row failed")
            return "held"
        return await original(ctx, run_id)

    monkeypatch.setattr(origin, "take_over_support", blocked)
    origin._review_cursor.clear()
    for _ in range(2):
        asyncio.run(origin.recover_support_reviews(state.actor.request, context))
    assert len(state.repository.list_recent()) == 6
    assert (
        state.repository.get_task(
            user_id=str(state.actor.user_id),
            task_id=state.repository.get(ids[-1]).metadata["task_context"]["task_id"],
        ).attempt
        == 2
    )


@pytest.fixture
def review_entry(receive, monkeypatch):
    from app.application import support_ticket_review as review
    from app.db.models.tenant import Tenant
    from app.db.models.user import User
    from app.fastapi_routes import xcmax_admin

    state, send, context = receive
    send()
    source = next(r for r in state.repository.list_recent() if r.intent == origin.INTENT)
    child = next(r for r in state.repository.list_recent() if r.intent == "xiaox.runtime")
    state.drain(child.run_id)
    owner = int(context["user_id"])
    tenant = int(context["tenant_id"])
    with state.actor.factory.begin() as db:
        db.get(User, owner).tier = "admin"
        db.add(User(id=991, tenant_id=92, tier="enterprise", market_user_id=92,
                    username="synthetic-customer", password="unused"))
        db.flush()
        db.add_all([Tenant(id=i, owner_user_id=u, code=f"virtual-{i}") for i, u in [(tenant, owner), (92, 991)]])
    monkeypatch.setattr(review, "request_runtime_context", lambda _: context)
    api = xcmax_admin._customer_tickets
    monkeypatch.setattr(api, "_gate", lambda _: None)
    assert origin.same_support_actor(source, child)
    child_context = child.metadata["runtime_context"]
    with monkeypatch.context() as changed:
        changed.setitem(child_context, "_actor_authorization", {})
        assert not origin.same_support_actor(source, child)
    return state, source, owner, api


@pytest.mark.parametrize("already_reported", [False, True])
def test_bound_review(review_entry, monkeypatch, already_reported):
    from datetime import UTC, datetime
    from fastapi import HTTPException
    from app.fastapi_routes import xcmax_admin
    state, source, owner, api = review_entry
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(xcmax_admin.router)
    client = TestClient(app)
    payload = dict(origin_id=source.run_id, customer_owner_id=991, customer_tenant_id=92,
                   market_user_id=92, ticket_no="virtual-42")
    def call(**changes):
        return asyncio.run(api.review_support_ticket(state.actor.request, 42, {**payload, **changes}))

    now = datetime.now(UTC).isoformat()
    supplements, actions, posts = [], [], []
    resolution = {}
    evidence = dict(loop=dict(supplements=supplements), resolution=resolution)
    ticket = dict(id=42, session_id=8, ticket_no="virtual-42", user_id=92, status="processing",
                  updated_at=now, evidence=evidence, intent="product_issue")
    proof = {}
    messages = []
    audits = [dict(ticket_id=42, actor_user_id=92, event_type="ticket_supplemented")]
    async def market(request, path, *, method="GET", json_body=None):
        if method == "POST":
            assert path == "/api/customer-service/tickets/42/reply"
            posts.append(json_body)
            return {"ticket": ticket}
        if path.endswith("&include_transcript=true"):
            return dict(session_id=8, ticket=ticket, messages=messages)
        if path.endswith("ticket_no=wrong"):
            raise HTTPException(404, "wrong ticket")

        assert path == "/api/customer-service/tickets/42/product-issue-review?market_user_id=92&ticket_no=virtual-42"
        return dict(ticket=ticket, execution_overview=dict(verification=proof), actions=actions, audit_logs=audits)
    monkeypatch.setattr(api, "_customer_ticket_proxy", market)
    with pytest.raises(HTTPException):
        call(customer_owner_id=992)
    with pytest.raises(HTTPException):
        call(ticket_no="wrong")
    path = "/api/xcmax/admin/customer-service/tickets/42/support-review"
    assert client.post(path, json={**payload, "accepted": True}).status_code == 422
    code = client.post(path, json=payload).json()["customer_supplement"]
    supplements.append(dict(user_id=91, note=code, at=now))
    assert call()["state"] == "awaiting_customer_binding"
    supplements[0]["user_id"] = 92
    assert call()["state"] == "awaiting_customer_binding"
    ticket["session_id"] = 9
    with pytest.raises(HTTPException):
        call()
    ticket["session_id"] = 8
    audits[0].update(actor_type="user", session_id=8, detail={"supplement_sha256": origin._canonical(supplements[0])})
    assert call()["state"] == "bound"
    proof.update(repair_verified=True, source="corp_download_deployment")
    resolution.update(repair_verified=True, repair_verified_at=now, repair_verified_by=proof["source"],
                      state="awaiting_customer_verification")
    if already_reported:
        ticket.update(status="awaiting_customer")
        messages.append(dict(id=9, ticket_id=42, role="assistant", payload={"origin": "corp_download_verification"},
                             created_at=now, content="虚拟原单核验回告"))
        assert call()["state"] == "reported" and not posts
        assert call()["state"] == "reported" and not posts
        return
    preview = call()
    assert preview["state"] == "verified" and not posts
    with pytest.raises(HTTPException):
        call(approve_snapshot="stale")
    assert call(approve_snapshot=preview["snapshot"])["state"] == "report_unknown"
    assert call(approve_snapshot=preview["snapshot"])["state"] == "report_unknown" and len(posts) == 1
    actions.append(dict(id=7, ticket_id=42, action_type="ticket.reply", status="completed",
                        target_type="session", target_id="8", request={"note": preview["preview"]},
                        result={"session_id": 8}, created_at=now, support_reply_request_id=posts[0]["request_id"]))
    assert call()["state"] == "report_unknown"
    messages.append(dict(id=9, ticket_id=42, role="assistant", payload={"origin": "admin_reply"},
                         created_at=now, content=preview["preview"]))
    assert call()["state"] == "reported"
    ticket.update(status="resolved", closed_at=now, decision_status="approved")
    resolution.update(state="resolved", closed_by_user_id=92, verification_mode="customer_decision", repair_verified_by="customer_decision")
    proof.update(customer_confirmed=True, source="customer_decision")
    assert not call()["accepted"]
    evidence["customer_decisions"] = [dict(decision="resolved", user_id=92, at=now, idempotency_key="virtual")]
    assert not call()["accepted"]
    audits.append(dict(ticket_id=42, session_id=8, actor_user_id=92, actor_type="user",
                       event_type="customer_issue_resolved", detail={"idempotency_key": "virtual"}))
    assert call()["accepted"]
    evidence["customer_decisions"].append(dict(decision="reopen"))
    assert call()["state"] == "reopened"
    task = state.repository.get_task(user_id=str(owner), task_id=source.metadata["task_context"]["task_id"])
    assert not task.metadata["support_case"]["accepted"] and len(posts) == 1


@pytest.mark.parametrize("prior_report", [False, True, "runtime"])
def test_readonly_review_cross_host_market(review_entry, monkeypatch, tmp_path, prior_report):
    """Exercise host support-review against actual isolated market HTTP and SQL."""
    from pathlib import Path
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine, event
    from sqlalchemy.orm import sessionmaker
    from app.fastapi_routes import xcmax_admin

    _, source, _, api = review_entry
    monkeypatch.syspath_prepend(str(next(Path(__file__).resolve().parents[3].glob("*/MODstore_deploy"))))
    from modstore_server import customer_service_api as market_api
    from modstore_server import auth_service, customer_delivery_failure, customer_service_delivery_payment_api
    from modstore_server.infrastructure import db as market_db
    from modstore_server.models import Base, User as MarketUser
    from modstore_server.models_cs import CustomerServiceTicket, CustomerServiceSession
    monkeypatch.setenv("MODSTORE_JWT_SECRET", "synthetic-only-secret-for-readonly-test")

    engine=create_engine(f"sqlite:///{tmp_path/'market.db'}")
    Base.metadata.create_all(engine)
    sf=sessionmaker(engine)
    monkeypatch.setattr(auth_service,"get_session_factory",lambda:sf)
    monkeypatch.setattr(market_db,"get_session_factory",lambda:sf)
    with sf.begin() as db:
        db.add_all([MarketUser(id=i,username=f"virtual{i}",password_hash="unused",is_admin=(i in (1,4))) for i in (1,4,92,93)])
        db.add_all([CustomerServiceSession(id=i,user_id=i) for i in (92,93)])
        for id,uid,intent in [(42,92,"product_issue"),(43,92,"custom_delivery"),(44,93,"product_issue")]:
            db.add(CustomerServiceTicket(id=id,user_id=uid,session_id=uid,ticket_no=f"virtual-{id}",intent=intent,status="processing"))
    market=FastAPI()
    market.include_router(market_api.router)
    mc=TestClient(market)
    def auth(i):
        return {"Authorization":"Bearer "+auth_service.create_access_token(i,f"virtual{i}",is_admin=(i in (1,4)))}
    def forbidden(*args,**kwargs):
        pytest.fail("unexpected market mutation/dispatch")
    monkeypatch.setattr(customer_delivery_failure,"reconcile_runtime_failures",forbidden)
    monkeypatch.setattr(customer_service_delivery_payment_api,"reconcile_custom_delivery_payment",forbidden)
    monkeypatch.setattr(market_api,"_schedule_customer_ticket_incident",forbidden)
    @event.listens_for(engine,"before_cursor_execute")
    def guard(conn,cursor,statement,parameters,context,executemany):
        # Seeding the customer authorization below is outside the read call.
        if in_review:
            assert statement.lstrip().upper().startswith(("SELECT","PRAGMA")),statement
    in_review=False
    async def wire(request,path,*,method="GET",json_body=None):
        nonlocal in_review
        if method == "POST":
            assert path == "/api/customer-service/tickets/42/reply" and json_body["expected_support_snapshot"]
            in_review=False
        else:
            assert method=="GET" and "/product-issue-review?" in path
        try:
            resp=mc.request(method,path,headers=auth(1),json=json_body)
            return resp.json() if resp.status_code==200 else JSONResponse(resp.json(),status_code=resp.status_code)
        finally:
            in_review=True
    monkeypatch.setattr(api,"_customer_ticket_proxy",wire)
    host=FastAPI()
    host.include_router(xcmax_admin.router)
    client=TestClient(host)
    def call(id, **changes):
        nonlocal in_review
        in_review=True
        try:
            body=dict(origin_id=source.run_id,customer_owner_id=991,customer_tenant_id=92,
                      market_user_id=92,ticket_no=f"virtual-{id}",**{})
            body.update(changes)
            return client.post(f"/api/xcmax/admin/customer-service/tickets/{id}/support-review",json=body)
        finally:
            in_review=False
    for id, changes in [(43,{}),(44,{}),(42,{"ticket_no":"wrong"}),(42,{"customer_owner_id":992})]:
        assert call(id,**changes).status_code in (403,404,409)
    result=call(42)
    assert result.status_code==200,result.text
    assert result.json()["state"]=="awaiting_customer_binding"
    code=result.json()["customer_supplement"]
    path="/api/customer-service/tickets/42"
    assert mc.post(path+"/supplement",headers=auth(93),json={"note":code}).status_code==404
    assert mc.post(path+"/supplement",headers=auth(92),json={"note":code}).status_code==200
    result=call(42)
    assert result.status_code==200,result.text
    assert result.json()["state"]=="bound"

    # Actual market human-assignment, independent retest and customer decision.
    def post(suffix, body, actor, expected=200):
        response=mc.post(path+suffix,headers=auth(actor),json=body)
        assert response.status_code==expected,response.text
        return response.json()
    post("/assign",{"assignee_id":1,"reason":"合成客服问题交由技术复核"},1)
    post("/accept",{"reason":"受理合成问题"},1)
    post("/diagnose",{"reason":"已复现合成问题"},1)
    if prior_report == "runtime":
        import runpy
        from modstore_server import customer_issue_release_provenance as provenance, models
        from modstore_server import customer_issue_shared_release as shared
        from modstore_server import incident_team_orchestrator as team
        from modstore_server.customer_delivery_receipts import trusted_host_release

        tests = Path(market_api.__file__).parents[1] / "tests"
        pipeline = runpy.run_path(str(tests / "test_customer_issue_delivery_pipeline.py"))
        signed = runpy.run_path(str(tests / "test_customer_issue_release_provenance.py"))
        for mod in (models, team):
            monkeypatch.setattr(mod, "get_session_factory", lambda: sf)
        pipeline["dispatch_repair"](monkeypatch, 42, 92)
        pipeline["github_fixture"](monkeypatch)
        monkeypatch.setattr(shared, "trusted_host_release", trusted_host_release)
        assert call(42).json()["state"] == "bound"
        sha, _ = signed["signed_feed"](monkeypatch, tmp_path, "c" * 40)
        monkeypatch.setattr(provenance, "_fetch_json", lambda url: {
            "status": "behind", "merge_base_commit": {"sha": sha}})
        assert shared.reconcile_shared_releases() == 1
        assert shared.reconcile_shared_releases() == 0
        report = call(42).json()
        assert report["state"] == "reported" and not report["accepted"], report
        target = mc.get("/api/customer-service/issues/pending-runtime", headers=auth(92),
                        params={"host_sha": sha}).json()["items"][0]["target"]
        receipt = {k: target[k] for k in ("host_sha","case_id","version","release_id","signed_metadata_sha256")}
        endpoint = "/api/customer-service/issues/42/runtime-receipt"
        receipt.update(receipt_id="installed",client_instance_id="virtual")
        assert mc.post(endpoint, headers=auth(92), json=receipt).status_code == 200
        assert not call(42).json()["accepted"]
        receipt.update(receipt_id="accept", customer_confirmed=True, confirmation_note="本人复测原问题已通过")
        assert mc.post(endpoint, headers=auth(93), json=receipt).status_code == 404
        assert mc.post(endpoint, headers=auth(92), json=receipt).status_code == 200
        assert mc.post(endpoint, headers=auth(92), json=receipt).json()["receipt"]["replayed"]
        accepted = call(42).json()
        assert accepted["accepted"] and accepted["message_id"] == report["message_id"], accepted
        monkeypatch.setattr("modstore_server.customer_issue_api._wake_owner_intake", lambda *_: None)
        reopened = mc.post("/api/customer-service/issues/42/decision", headers=auth(92), json={
            "decision": "reopen", "note": "原问题再次出现", "idempotency_key": "virtual-reopen"})
        assert reopened.status_code == 200, reopened.text
        assert call(42).json()["state"] == "reopened"
        assert mc.post(endpoint, headers=auth(92), json=receipt).json()["receipt"]["replayed"]
        assert not call(42).json()["accepted"]
        return
    post("/result",{"text":"独立检查已通过","fault_remains":False},1,403)
    post("/result",{"text":"独立检查已通过","fault_remains":False},4)
    result=call(42)
    assert result.status_code==200,result.text
    preview=result.json()
    assert preview["state"]=="verified" and not preview["accepted"],preview
    assert call(42,approve_snapshot="stale").status_code==409
    if prior_report:
        # Another authorized administrator may have reported while host approval was pending.
        # Different body/key must not trigger another send or falsely attribute their receipt.
        assert mc.post(path+"/reply",headers=auth(4),json={
            "note":"另一管理员已经回告原客户","request_id":str(uuid4()),
            "expected_support_snapshot":preview["snapshot"],
        }).status_code==200
        result=call(42,approve_snapshot=preview["snapshot"])
        assert result.status_code==200,result.text
        assert result.json()["state"]=="report_unknown" and not result.json()["accepted"]
        latest=mc.get(path+"/product-issue-review",headers=auth(1),
            params={"market_user_id":92,"ticket_no":"virtual-42"}).json()["ticket"]
        fields=("id","ticket_no","user_id","session_id","intent","status","updated_at","evidence")
        assert mc.post(path+"/reply",headers=auth(1),json={
            "note":"不能重复回告","request_id":str(uuid4()),
            "expected_support_snapshot":origin._canonical([latest[k] for k in fields]),
        }).status_code==409
        with sf() as db:
            from modstore_server.models_cs import CustomerServiceAction,CustomerServiceMessage
            assert db.query(CustomerServiceAction).filter_by(ticket_id=42,action_type="ticket.reply").count()==1
            assert db.query(CustomerServiceMessage).filter_by(ticket_id=42,role="assistant").count()==1
        return
    result=call(42,approve_snapshot=preview["snapshot"])
    assert result.status_code==200,result.text
    assert result.json()["state"]=="reported" and not result.json()["accepted"],result.json()
    assert call(42,approve_snapshot=preview["snapshot"]).json()["state"]=="reported"
    with sf() as db:
        from modstore_server.models_cs import CustomerServiceAction, CustomerServiceMessage
        assert db.query(CustomerServiceAction).filter_by(ticket_id=42,action_type="ticket.reply").count()==1
        assert db.query(CustomerServiceMessage).filter_by(ticket_id=42,role="assistant").count()==1
        assert db.get(CustomerServiceTicket,42).status=="awaiting_customer"
    decision={"decision":"resolved","note":"我已独立复核原问题","idempotency_key":"virtual-original-accept"}
    endpoint="/api/customer-service/issues/42/decision"
    assert mc.post(endpoint,headers=auth(93),json=decision).status_code==404
    assert mc.post(endpoint,headers=auth(92),json=decision).status_code==200
    result=call(42)
    assert result.status_code==200,result.text
    assert result.json()["state"]=="accepted" and result.json()["accepted"],result.json()
    assert mc.post(endpoint,headers=auth(92),json=decision).json()["replayed"]
    assert call(42).json()["accepted"]
